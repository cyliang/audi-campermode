# Agent instructions

- Read README.md, docs/camper-mode.md and docs/verification.md. Preserve LICENSE,
  vendor licenses, LICENSES/ and THIRD_PARTY_NOTICES.md.
- Runtime is `python -m audi_campermode` on macOS/Linux or Docker. Native data
  defaults to .private; Docker uses /data. Serve exposes UI, camper and MCP;
  startup makes no Audi requests. Use `serve --simulate` or demo for offline tests.
- Keep official Auth0 PKCE login, TW market discovery and an explicitly configured
  VIN. Do not infer entitlement from a regional host or fall back to another market.
  Do not collect passwords, automate consent, spoof attestation or use phone UI automation.
- Never commit tokens, codes, VINs, raw responses or private diagnostics. Use
  synthetic test identifiers. Preserve permissions, locks, binding, fsync and
  atomic writes. Persist token rotations before use; never replay an ambiguous refresh.
  Preserve existing MCP tokens/scopes when starting with existing data.
- START/STOP are bodyless and never change climate settings. Keep vendor guards.
  Standalone START has no SOC gate or pre-read; confirm newer ON. A new explicit
  single START may proceed after a prior unknown outcome; never replay one request.
- Preserve the continuation contract in docs/camper-mode.md: STOP acceptance then
  START with no status read between, newer ON plus same-snapshot remaining time,
  already-ON takeover, short-cycle expiry restart and bounded final OFF confirmation.
- Camper duration is at most 24 hours. Battery protection defaults to 30%; explicit
  null disables all SOC gates. Manual stop, deadline or low/unknown/stale SOC
  under enabled battery protection cancels pending START. Preserve monotonic timing, timestamp watermarks and
  cancellation generation; original stop reasons stay separate from cleanup errors.
- Do not add future-start reservations or restore operations/schedules on restart.
  Keep live and simulation controllers/routes separate. HTTP acceptance is not execution.
- UI has no user authentication. Keep localhost/private-network restrictions,
  Host/Origin/CSRF and actual proxy-peer checks; MCP tokens do not protect UI.
- Before replacing a service, verify it is idle, preserve current private data and
  rollback, then check UI/MCP with local status. Do not restore old refresh tokens.
  Code changes and deployment do not authorize Audi queries or vehicle commands.
- Run pytest, offline demo, Compose config, image build and network-disabled smoke
  from docs/verification.md. HTTP tests need localhost sockets. Record real login,
  refresh, reads, single switches and continuation separately from synthetic results.
