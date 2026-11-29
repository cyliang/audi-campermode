"""Run through stdin in a --network none container with a fresh /data tmpfs."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path
import threading
import time
from unittest.mock import patch

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from audi_campermode.connect_service import ConnectService
from audi_campermode.controller import Controller
from audi_campermode.http_app import HTTPServer
from audi_campermode.mcp_auth import create_credentials
from audi_campermode.service import VehicleService, Service
from audi_campermode.simulation import FakeClock, SimulatedBackend


def smoke(live):
    directory=Path('/data')/('live-synthetic' if live else 'simulation')
    clock=FakeClock();backend=SimulatedBackend(clock)
    backend.read_full=lambda cancelled: {'data':{'selectivestatus':{'access':{'synthetic':True}},
                                                'parkingposition':{'lat':1.2,'lon':2.3}},'complete':False}
    vehicle=VehicleService(directory,camper_enabled=True) if live else None
    if vehicle:
        def wait(seconds):clock.advance(seconds);time.sleep(.001)
        vehicle._wait=wait
    simulation=Service(Controller(backend,clock=clock),backend_name='simulated',controls_enabled=True) if not live else None
    connect=ConnectService(directory,vehicle=vehicle,simulation=simulation)
    create_credentials(directory,'smoke',['simulation','read','refresh','climate','camper'])
    token=(directory/'mcp/client-token').read_text().strip()
    server=HTTPServer(connect,directory/'mcp/auth.json','127.0.0.1',0)
    thread=threading.Thread(target=server.serve_forever);thread.start()
    url=f'http://127.0.0.1:{server.server_port}'
    async def run():
        for _ in range(100):
            if server.server.started:break
            await asyncio.sleep(.01)
        async with httpx2.AsyncClient(headers={'Authorization':'Bearer '+token}) as http:
            assert (await http.get(url+'/')).status_code==200
            async with Client(streamable_http_client(url+'/mcp',http_client=http)) as client:
                async def call(name,args={}):
                    result=await client.call_tool(name,args)
                    assert not result.is_error,result.content
                    return result.structured_content
                async def until(fn):
                    for _ in range(500):
                        if simulation:connect.tick();clock.advance(1)
                        value=await fn()
                        if value:return value
                        await asyncio.sleep(.005)
                    raise AssertionError('synthetic confirmation timeout')
                if live:
                    read=await call('audi_read_vehicle',{'request_id':'smoke_read_001'})
                    async def ready():
                        op=await call('audi_get_operation',{'operation_id':read['operation_id']})
                        return op['state']=='succeeded' and op
                    record=await until(ready)
                    snap=await call('audi_get_vehicle_snapshot',{'snapshot_id':record['result']['snapshot_id']})
                    assert any(e['path'].endswith('/parkingposition/lat') for e in snap['entries'])
                name='audi_start_camper' if live else 'audi_simulation_start'
                start=await call(name,{'request_id':'smoke_start_001','total_hours':1})
                async def running():
                    status=await call('audi_get_status')
                    camper=status['vehicle']['camper'] if live else status['simulation']
                    return camper and camper['cycles_confirmed']>0 and camper
                camper=await until(running)
                if live:
                    assert 'simulation' not in await call('audi_get_status')
                    updated=await call('audi_update_camper',{'request_id':'smoke_update_001','session_id':camper['session_id'],
                                                            'total_hours':2,'min_battery_percent':None})
                    assert updated['state']=='succeeded'
                    assert updated['result']['settings']['total_seconds']==7200
                    assert backend.commands==['start']
                stop=await call('audi_stop_camper' if live else 'audi_simulation_stop',{'request_id':'smoke_stop_001'})
                async def stopped():
                    op=await call('audi_get_operation',{'operation_id':stop['operation_id']})
                    return op['state']=='succeeded' and op
                done=await until(stopped)
                assert done['result']['camper']['stop_confirmed']
                resource=await client.read_resource('skill://audi-camper/SKILL.md')
                assert 'audi_update_camper' in resource.contents[0].text
    try:
        with patch('audi_campermode.service.open_backend',return_value=backend), \
             patch('audi_campermode.service.Controller',lambda b,**kw:Controller(b,clock=clock,**kw)):
            asyncio.run(run())
            if vehicle:vehicle.shutdown()
    finally:server.shutdown();thread.join();server.server_close();connect.close()
    assert backend.commands==['start','stop']
    if live:
        subprocess.run([sys.executable,'-c',"""
from pathlib import Path
from audi_campermode.connect_service import ConnectService
from audi_campermode.service import VehicleService
from unittest.mock import patch
p=Path('/data/live-synthetic')
with patch('audi_campermode.service.open_backend',side_effect=AssertionError('must not contact Audi')):
    v=VehicleService(p,camper_enabled=True)
    c=ConnectService(p,vehicle=v)
    state=c.status()
    assert state['snapshot']['restored'] and state['snapshot']['persisted']
    assert state['vehicle']['observation']['climate']=='off'
    assert state['vehicle']['observation_restored']
    assert state['vehicle']['operation'] is None and state['vehicle']['camper'] is None
    assert c.snapshots.get(state['snapshot']['snapshot_id'])['entries']
    assert v._worker is None
    c.close()
print('fresh process: persisted telemetry restored; no operation resumed')
"""],check=True)
    print(json.dumps({'mode':'synthetic-live-owner' if live else 'simulation','start_confirmed':True,
                      'stop_confirmed':True,'skill_read':True,'network':'disabled','private_volume':False}))

smoke(False)
smoke(True)

def default_startup():
    """Exercise the documented first boot, web setup, MCP and restart path."""
    directory = Path('/data/default-startup')
    marker = directory / 'provider-attempted'
    child = '''
from pathlib import Path
from unittest.mock import patch
from audi_campermode.__main__ import main

def forbidden(*args, **kwargs):
    Path('/data/default-startup/provider-attempted').write_text('attempted')
    raise AssertionError('startup must not contact Audi')
with patch('audi_campermode.market.JsonTransport.request', side_effect=forbidden):
    raise SystemExit(main())
'''
    identity = 'A' * 17
    saved_token = None
    for cycle in range(2):
        process = subprocess.Popen([sys.executable, '-c', child, '--data-dir', str(directory),
                                    'serve', '--port', '18085'], stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True)
        try:
            async def check():
                nonlocal saved_token
                base = 'http://127.0.0.1:18085'
                async with httpx2.AsyncClient() as http:
                    for _ in range(200):
                        try:
                            status = await http.get(base + '/api/status')
                            if status.status_code == 200:
                                break
                        except httpx2.RequestError:
                            pass
                        await asyncio.sleep(.025)
                    else:
                        raise AssertionError('default startup timed out')
                    state = status.json()
                    assert state['vehicle']['camper_enabled']
                    assert state['vehicle']['operation'] is None
                    assert not state['connect']['active_operations']
                    assert (await http.get(base + '/mcp')).status_code == 401
                    token = (directory / 'mcp/client-token').read_text().strip()
                    if cycle == 0:
                        assert not state['vehicle']['vehicle_configured']
                        setup = await http.post(base + '/api/vehicle/configure',
                            headers={'Origin': base, 'X-CSRF-Token': state['csrf']},
                            json={'vin': identity})
                        assert setup.status_code == 200
                        assert setup.json() == {'vehicle_configured': True}
                        saved_token = token
                    else:
                        assert state['vehicle']['vehicle_configured']
                        assert saved_token == token
                async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
                    async with Client(streamable_http_client(base + '/mcp', http_client=http)) as client:
                        catalog = await client.list_tools()
                        assert len(catalog.tools) == 12
                        local = await client.call_tool('audi_get_status', {})
                        assert not local.is_error
                        assert local.structured_content['vehicle']['vehicle_configured']
                        capabilities = await client.call_tool('audi_get_capabilities', {})
                        assert set(capabilities.structured_content['granted_scopes']) == {'status','read','refresh','climate','camper'}
            asyncio.run(check())
        finally:
            process.terminate()
            try:
                output = process.communicate(timeout=10)[0]
            except subprocess.TimeoutExpired:
                process.kill()
                output = process.communicate()[0]
                raise AssertionError('default service did not shut down')
        assert process.returncode == 0
        assert identity not in output and saved_token not in output
        assert not marker.exists() and not (directory / 'market.json').exists()
    print(json.dumps({'default_startup':'passed','web_vin_setup':True,'mcp_tools':12,
                      'all_live_scopes':True,'credential_preserved_on_restart':True,'audi_requests':0}))


default_startup()
