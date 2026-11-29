# Audi connector guard excerpts

These excerpts derive from
[CarConnectivity-connector-audi at `cb3f53e3289da1d92b247a0d4e2fb996118ce1fb`](https://github.com/acfischer42/CarConnectivity-connector-audi/blob/cb3f53e3289da1d92b247a0d4e2fb996118ce1fb/src/carconnectivity_connectors/audi/connector.py),
Copyright (c) 2025 Achim Fischer, under the [MIT license](LICENSE).

The excerpts have been modified to reject climate-setting changes for the
explicitly configured vehicle and to route only bodyless START/STOP commands.
Offline regression tests supply the upstream framework objects. The standalone
runtime lives in `src/audi_campermode`; this directory is not an installed
CarConnectivity connector.

The original license file is retained unchanged. See
[THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md) for derived runtime
portions and other sources.
