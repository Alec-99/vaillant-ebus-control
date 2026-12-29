# Changelog

All public versions are curated from reviewed changes in the maintainer's private development source. Private research logs and intermediate commits are not mirrored.

## 0.2.3 — Passive offline decoder inside the add-on

- Add explicit administrator-only local decoding of the same stable bounded native snapshot as the raw ZIP export. Preview the last recognized record per family in the current log and download all recognized records plus evidence counts as private JSON.
- Verify pinned record format, native-file SHA-256, escaped wire CRC, command/response acknowledgements and exact widths. Status01Evidence9, Status02 and DateTime are experimental observations only; never infer the unknown final two Status01 bytes or assign semantics to the opaque state code.
- No change to the live BAI CSV profile, MQTT fields, sensor freshness, raw-capture default, adapter startup or heating commands. No automatic decoding, storage or upload; a snapshot containing sent-direction records is refused. Physical semantics and native firmware compatibility are not established.

## 0.2.2 — Monitor data quality and migration preview

- Treat fault, missing, replayed and expired sensor readings conservatively; the room/outdoor demand is simulation only and requires a fresh, valid pair.
- Validate known cache reply status tokens and distinguish query time from unknown physical observation time.
- Keep telemetry schema 1 and existing MQTT field names; the old `flow_target_c` is intentionally null/unavailable rather than a falsely identified target. Add parallel schema 2 with `boiler_target_c` and an explicitly unknown reference, and aligned read-only Ingress status.
- Clear or suppress stale producer status and values; maintain bounded debugger history without treating it as live measurement.
- Add strict structured input validation and migration/recovery regressions.
- Add separate, default-off native byte-log preview using the pinned daemon’s byte logger, with fixed private files and explicit administrator-only bounded ZIP export. Native rotation is not a hard quota; supervise a short test and stop capture. Existing passive decoder, adapter launcher, default bus-disabled configuration and monitor-only boundaries are unchanged.

**Experimental:** previous publishers must supply valid recent timestamps, stable source and explicit `quality: "ok"`; legacy consumers must handle null target values. See the [migration and rollback checklist](docs/INSTALLATION.md#upgrade-to-022-preview). The native byte-log preview does not reconstruct verified frames or perform parameter discovery. Local pure tests are separate from Home Assistant image installation, actual broker/adapter compatibility or field acceptance; those gates remain outstanding.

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
