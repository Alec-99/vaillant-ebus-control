# Changelog

All public versions are curated from reviewed changes in the maintainer's private development source. Private research logs and intermediate commits are not mirrored.

## 0.2.1 — Passive ebusd startup correction

- Fixed startup of the bundled ebusd in strict read-only mode: the prior image used an HTTPS configuration source incompatible with passive startup without scanning.
- Bundled a pinned, minimal GPL-3.0-compatible Vaillant BAI HW7401 passive decoder profile and verified it before opening the adapter.
- Disabled daemon polling (`--pollinterval=0`), retained `--readonly`, and restricted the local command interface to the container.
- Added safe failure handling for missing or invalid decoder configurations and tests using an isolated simulated enhanced TCP adapter.
- Confirmed successful initialization and synthetic temperature decoding in CI, **not** on a physical heating system.

**Still experimental:** no heating writes or active scans; the thermostat remains in charge. The decoder only recognizes selected passive BAI telegrams and cannot guarantee all eight metrics will be available. The old ebusd instance must be stopped before allowing this add-on to use the same adapter.

## 0.2.0 — Initial public preview

- Eight-tab offline demo and add-on Ingress UI.
- Read-only MQTT diagnostic viewer, bounded event stream and backend status.
- Typed BAI cache telemetry with explicit availability and *unverified freshness* states.
- Restricted allowlisted ebusd cache terminal; no shell or physical boiler writes.
- Simulated thermostat, heating curves, pump and return-temperature hysteresis.
- Home Assistant add-on structure and local mock-Supervisor/Mosquitto CI coverage.
- First privacy-reviewed public source export; independent public Git history.

**Limitations:** not validated on production Home Assistant OS or an actual heating system; do not treat simulations or cached data as physical measurements.
