# Third-party sources and licenses

audi-campermode is distributed under the MIT license. The original upstream
[LICENSE](LICENSE) is retained byte-for-byte. The notices below also apply to
the reused and adapted portions; distributing this project does not replace
their original copyright notices.

## Source provenance

| Source | Fixed source version | Reused or adapted portions | License text |
| --- | --- | --- | --- |
| [CarConnectivity-plugin-campermode](https://github.com/cryptomilk/CarConnectivity-plugin-campermode) | [`5cbdd3eeef54ff62e065e3009756dcb71a4b0819`](https://github.com/cryptomilk/CarConnectivity-plugin-campermode/tree/5cbdd3eeef54ff62e065e3009756dcb71a4b0819) | Project ancestry and original camper-mode implementation. Its complete history through this version is retained. | [MIT; Copyright 2026 Andreas Schneider](LICENSE) |
| [CarConnectivity-connector-audi](https://github.com/acfischer42/CarConnectivity-connector-audi) | [`cb3f53e3289da1d92b247a0d4e2fb996118ce1fb`](https://github.com/acfischer42/CarConnectivity-connector-audi/tree/cb3f53e3289da1d92b247a0d4e2fb996118ce1fb) | Modified guard excerpts under `vendor/`, Audi BFF service paths and telemetry interpretation in `backend.py` and `vehicle_fields.py`. | [MIT; Copyright 2025 Achim Fischer](LICENSES/CarConnectivity-connector-audi-MIT.txt) |
| [AudiConnect / audi_connect_ha](https://github.com/audiconnect/audi_connect_ha) | [`abc6f2910928703609bd39e1a0a38abc89ccd25d` (#905)](https://github.com/audiconnect/audi_connect_ha/commit/abc6f2910928703609bd39e1a0a38abc89ccd25d) | Auth0/PKCE flow and request construction in `auth0.py`, callback validation in `login_web.py`, API header conventions in `market.py`, and selected telemetry field interpretation in `vehicle_fields.py`. | [MIT; Copyright 2019 Arjen van Rhijn @arjenvrh](LICENSES/AudiConnect-MIT.txt) |

The Audi connector's original license also remains at
[`vendor/carconnectivity-connector-audi/LICENSE`](vendor/carconnectivity-connector-audi/LICENSE).
The retained connector excerpts have been modified for this project's
bodyless, single-vehicle climate controls and offline tests.

AudiConnect sources reviewed for the derived behavior are
[`audi_services.py`](https://github.com/audiconnect/audi_connect_ha/blob/abc6f2910928703609bd39e1a0a38abc89ccd25d/custom_components/audiconnect/audi_services.py),
[`config_flow.py`](https://github.com/audiconnect/audi_connect_ha/blob/abc6f2910928703609bd39e1a0a38abc89ccd25d/custom_components/audiconnect/config_flow.py),
[`audi_api.py`](https://github.com/audiconnect/audi_connect_ha/blob/abc6f2910928703609bd39e1a0a38abc89ccd25d/custom_components/audiconnect/audi_api.py),
and [`audi_models.py`](https://github.com/audiconnect/audi_connect_ha/blob/abc6f2910928703609bd39e1a0a38abc89ccd25d/custom_components/audiconnect/audi_models.py).
This project's transport, token storage, confirmation and cancellation
behavior has been adapted.

## Runtime dependencies

Exact direct and transitive runtime versions are pinned in
[`requirements.lock`](requirements.lock). Their installed distributions retain
their own copyright and license files in Python's `.dist-info` directories.
Those files remain in the Docker image.

The locked dependencies use these license families:

- MIT: annotated-types, AnyIO, attrs, h11, jsonschema,
  jsonschema-specifications, mcp, mcp-types, Pydantic, pydantic-core, PyJWT,
  PyYAML, referencing, rpds-py, truststore and typing-inspection.
- MIT-0: cffi.
- BSD-3-Clause: Click, HTTPCore2, HTTPX2, idna, pycparser, sse-starlette,
  Starlette and Uvicorn.
- Apache-2.0: OpenTelemetry API and python-multipart.
- Apache-2.0 OR BSD-3-Clause: cryptography.
- PSF-2.0: typing-extensions.

The camper Skill uses the Model Context Protocol Skills extension (SEP-2640)
through the official MCP Python SDK. The Python/container base and its system
components retain their respective licenses.

Source and wheel distributions include `LICENSE`, this file and the complete
source-project license texts in `LICENSES/`. Docker copies the same notices
to `/app/`; dependency licenses remain with their installed distributions.
