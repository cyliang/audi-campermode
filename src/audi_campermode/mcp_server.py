"""Official SDK tools and the SEP-2640 skill extension. No vehicle HTTP here."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Annotated, Any
from functools import wraps

import anyio
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp_types import RequestParams, PaginatedRequestParams, CallToolResult, TextContent
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import Field, ConfigDict, create_model
from mcp.server.mcpserver.tools import Tool
import yaml

SKILL_URI = 'skill://audi-camper/SKILL.md'
REQUEST = Annotated[str, Field(min_length=8, max_length=96, pattern=r'^[A-Za-z0-9_-]+$')]
HOURS = Annotated[float, Field(strict=True, ge=1/60, le=24, allow_inf_nan=False)]
BATTERY = Annotated[float, Field(strict=True, ge=0, le=100, allow_inf_nan=False)]


class GetSkillParams(RequestParams):
    uri: str


class CamperSkill(Extension):
    """SDK 2.3 extension binding; only one immutable packaged skill is served."""
    identifier = 'io.modelcontextprotocol/skills'

    def __init__(self):
        self.data = Path(__file__).with_name('skills').joinpath('audi-camper/SKILL.md').read_bytes()
        self.text = self.data.decode('utf-8')
        frontmatter = yaml.safe_load(self.text.split('---', 2)[1])
        if frontmatter.get('name') != 'audi-camper' or not frontmatter.get('description'):
            raise ValueError('invalid_bundled_skill')
        self.entry = {'uri': SKILL_URI, 'frontmatter':frontmatter, 'resources':[
            {'uri':SKILL_URI, 'digest':'sha256:' + hashlib.sha256(self.data).hexdigest(), 'size':len(self.data)}]}

    def methods(self):
        return [MethodBinding('skills/list', PaginatedRequestParams, self.list, MODERN_PROTOCOL_VERSIONS),
                MethodBinding('skills/get', GetSkillParams, self.get, MODERN_PROTOCOL_VERSIONS)]

    async def list(self, ctx, params):
        if params.cursor:
            raise MCPError(code=-32602, message='invalid_cursor')
        return {'resultType':'complete', 'skills':[self.entry], 'ttlMs':300000, 'cacheScope':'private'}

    async def get(self, ctx, params):
        if params.uri != SKILL_URI:
            raise MCPError(code=-32602, message='skill_not_found')
        return {'resultType':'complete', 'skill':self.entry, 'ttlMs':300000, 'cacheScope':'private'}


def make_mcp(connect):
    skill = CamperSkill()
    registered = []
    def tool(**kwargs):
        def register(fn):
            @wraps(fn)
            async def wrapped(*args, **kw):
                result = await fn(*args, **kw)
                failed = result.get('accepted') is False
                summary = result.get('state', 'ok')
                if result.get('operation_id'):
                    summary += ': ' + result['operation_id']
                if (result.get('result') or {}).get('snapshot_complete') is False:
                    summary += ' (partial snapshot)'
                if failed:
                    summary += ': ' + (result.get('result') or {}).get('error', {}).get('code', 'check_operation')
                return CallToolResult(content=[TextContent(type='text', text=summary)],
                                      structured_content=result, is_error=failed)
            item = Tool.from_function(wrapped, structured_output=True, **kwargs)
            item.fn_metadata.arg_model = create_model(item.fn_metadata.arg_model.__name__,
                __base__=item.fn_metadata.arg_model, __config__=ConfigDict(extra='forbid', hide_input_in_errors=True))
            item.parameters = item.fn_metadata.arg_model.model_json_schema()
            registered.append(item)
            return fn
        return register

    def annotation(readonly, external=False):
        return {'readOnlyHint':readonly, 'destructiveHint':not readonly,
                'idempotentHint':readonly, 'openWorldHint':external}

    def principal(ctx):
        request = ctx.request_context.request
        if request is None or 'audi_principal' not in request.scope:
            raise ToolError('authentication_required')
        return request.scope['audi_principal']

    async def invoke(fn, *args, **kwargs):
        try:
            return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))
        except ValueError as error:
            # Only application-owned, identifier-shaped codes may leave this boundary.
            code = str(error)
            if len(code) > 80 or not code.replace('_','').isalnum():
                code = 'invalid_request'
            raise ToolError(code) from None
        except Exception:
            raise ToolError('operation_failed_check_status') from None

    async def submit(ctx, command, request_id, payload):
        result = await invoke(connect.submit, command, payload, principal=principal(ctx),
                              request_id=request_id, source='mcp')
        return result

    @tool(annotations=annotation(True))
    async def audi_get_status() -> dict[str, Any]:
        """Read local cached status, auth health, active operations and camper session_id/settings. No Audi request. Each vehicle field has its own provider timestamp; cached is not live. Use read_vehicle for vehicle telemetry."""
        return await invoke(connect.status)

    @tool(annotations=annotation(True))
    async def audi_get_capabilities(ctx: Context) -> dict[str, Any]:
        """Inspect implemented and enabled features. Provider-reported capability is not proof that a control is available. No vehicle request."""
        return {**connect.capabilities(), 'granted_scopes':ctx.request_context.request.scope['audi_scopes']}

    @tool(annotations=annotation(True))
    async def audi_get_operation(ctx: Context, operation_id: REQUEST | None = None, request_id: REQUEST | None = None) -> dict[str, Any]:
        """Query one exact operation; supply exactly one ID. Retry lookup with the original request_id after lost replies. accepted/running is not vehicle confirmation. Results include snapshot_id for vehicle telemetry; no Audi request."""
        return await invoke(connect.get_operation, principal(ctx), operation_id=operation_id, request_id=request_id)

    @tool(annotations=annotation(True))
    async def audi_get_vehicle_snapshot(snapshot_id: REQUEST, cursor: str | None = None) -> dict[str, Any]:
        """Read saved vehicle status: access, charging, climate, mileage/service, last short-term and long-term trips, parking and selected read-only settings/timers. Entries include label, value, display, unit, quality and captured_at. Trip durations are in minutes and captured_at is the trip end time. quality=inferred marks uncertain interpretation. Follow next_cursor until null and check stale/restored. No Audi request."""
        return await invoke(connect.snapshots.get, snapshot_id, cursor)

    @tool(annotations=annotation(True))
    async def audi_get_login_link() -> dict[str, Any]:
        """Return the human-operated Audi browser login page. Do not collect passwords or callback URLs. No OAuth flow or vehicle request is started."""
        return {'url':connect.origin + '/audi', 'mode':connect.mode, 'login_available':connect.vehicle is not None}

    if connect.vehicle:
        @tool(annotations=annotation(True, True))
        async def audi_read_vehicle(request_id: REQUEST, ctx: Context) -> dict[str, Any]:
            """Query Audi status, parking position and last short-term and long-term trips. Returns operation_id then snapshot_id via get_operation; get_vehicle_snapshot provides reviewed fields. Unknown fields are omitted; partial errors are reported. No wakeup. Busy during camper; use saved snapshots. Readable settings do not grant control support."""
            return await submit(ctx, 'read', request_id, {})

        @tool(annotations=annotation(False, True))
        async def audi_refresh_vehicle(request_id: REQUEST, ctx: Context) -> dict[str, Any]:
            """Explicitly request vehicle wakeup/update and bounded confirmation, then collect vehicle telemetry. A newer SOC does not make every field current. Returns an operation ID; retain request_id on retry. Busy during camper."""
            return await submit(ctx, 'refresh', request_id, {})

        @tool(annotations=annotation(False, True))
        async def audi_start_climate(request_id: REQUEST, ctx: Context) -> dict[str, Any]:
            """Start climate once with no settings body. No pre-command status read or SOC gate; confirms newer ON. Not camper continuation. Accepted is not execution; query operation. Never replace a timed-out request_id with a fresh one."""
            return await submit(ctx, 'start', request_id, {})

        @tool(annotations=annotation(False, True))
        async def audi_stop_climate(request_id: REQUEST, ctx: Context) -> dict[str, Any]:
            """Cancel pending START including camper and stop climate; track until newer OFF or explicit failure. Stop takes priority over a busy worker, but cannot recall an already dispatched HTTP request."""
            return await submit(ctx, 'stop', request_id, {})

        if connect.vehicle.camper_enabled:
            @tool(annotations=annotation(False, True))
            async def audi_start_camper(request_id: REQUEST, ctx: Context, total_hours: HOURS = 2,
                                        min_battery_percent: BATTERY | None = 30) -> dict[str, Any]:
                """Begin camper or adopt existing auxiliary climate ON. Total limit is 1 minute–24 hours from original start. Battery defaults 30%; explicit null disables protection. Service owns continuation and cleanup. Consult bundled audi-camper skill for workflows; query first-cycle ON confirmation."""
                return await submit(ctx, 'camper', request_id, {'total_minutes':total_hours*60, 'min_battery_percent':min_battery_percent})

            @tool(annotations=annotation(False, True))
            async def audi_update_camper(request_id: REQUEST, session_id: REQUEST, total_hours: HOURS,
                                         min_battery_percent: BATTERY | None, ctx: Context) -> dict[str, Any]:
                """Apply complete settings to the current session_id from status. Total hours count from original start, not now; preserve values the user did not change. No restart or rescheduling. Null explicitly disables battery protection. Ended/stopping sessions cannot resume. Applied settings may trigger stop; setting success is not OFF confirmation."""
                return await submit(ctx, 'camper_update', request_id, {'session_id':session_id, 'total_minutes':total_hours*60, 'min_battery_percent':min_battery_percent})

            @tool(annotations=annotation(False, True))
            async def audi_stop_camper(request_id: REQUEST, ctx: Context) -> dict[str, Any]:
                """Cancel the active camper and track bounded final OFF confirmation. No active camper is a no-op, not evidence climate is OFF; use stop_climate to stop independently running climate."""
                return await submit(ctx, 'camper_stop', request_id, {})
    else:
        @tool(annotations=annotation(False))
        async def audi_simulation_start(request_id: REQUEST, ctx: Context, total_hours: HOURS = 2,
                                         min_battery_percent: BATTERY | None = 30) -> dict[str, Any]:
            """Start offline simulated continuation only. Never controls or verifies a real vehicle. No future-start scheduling."""
            return await submit(ctx, 'simulation_start', request_id, {'total_minutes':total_hours*60, 'min_battery_percent':min_battery_percent})

        @tool(annotations=annotation(False))
        async def audi_simulation_stop(request_id: REQUEST, ctx: Context) -> dict[str, Any]:
            """Stop the offline simulation; never reports real vehicle OFF."""
            return await submit(ctx, 'simulation_stop', request_id, {})
    mcp = MCPServer('audi-connect', version='1.0.0', extensions=[skill], tools=registered, log_level='CRITICAL',
                    instructions='Audi Connect for one configured TW vehicle. Read tools expose timestamped provider data; '
                    'refresh explicitly wakes the vehicle. Accepted is not confirmed. Use the same request_id after timeout. '
                    'The bundled audi-camper skill describes camper workflows. No future-start reservations or climate settings.')

    @mcp.resource(SKILL_URI, mime_type='text/markdown')
    def camper_skill() -> str:
        return skill.text
    return mcp
