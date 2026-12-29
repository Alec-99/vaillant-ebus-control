# Vaillant eBUS Monitor — app documentation

This is an **experimental, monitor-only** Home Assistant app. The physical thermostat remains responsible for heating and hot water.

**Defaults `enable_bus: false` and `raw_capture: false`**: the combined app does not contact an eBUS adapter. It connects to Home Assistant MQTT for simulated state and optional read-only status display. All MQTT climate settings are simulated only and may be persisted in the add-on's data folder.

If an operator explicitly enables the bundled ebusd, **stop any existing daemon using the same enhanced adapter first**. Version 0.2.1 bundles a pinned GPLv3-derived Vaillant BAI HW7401 passive decoder and checks it before connecting. The daemon runs with strict `--readonly`, a fixed local configuration directory and `--pollinterval=0`. It cannot actively scan, transmit SetMode or override the pump. Only selected matching incoming BAI telegrams populate the cache; unavailable registers remain empty. Cached values have no verified physical measurement timestamps. This implementation was tested with a simulated adapter, not a physical boiler.

If decoder validation fails, review the logs and restart after correcting the image or settings. To roll back, **stop the combined add-on first**, then restart the original ebusd with its previous settings. You can also keep this WebUI in parallel with the original ebusd by setting `enable_bus: false`.

Open the interface with **Open Web UI** after starting the add-on. It is served behind Home Assistant administrator Ingress; there is no supported public HTTP port. The ebusd terminal accepts only a fixed allowlist of cache reads. The browser MQTT debugger is similarly restricted to monitored topics and cannot publish.

## Reading the monitor

- A connected MQTT viewer can outlive the controller. Check the producer statement and the age of its last accepted runtime message. A retained online statement alone does not establish readiness. Ingress waits for new reports and hides old values on disconnect, timeout or status failure. The MQTT debugger still contains message history.
- Adapter configuration, decoder readiness and the number of usable cache fields are separate. Decoder readiness is unknown. A successful cache query has a query time, but the original physical observation time is unknown. Different fields may come from different telegrams. A missing or faulty flow or return status yields no temperature. Zero with a healthy status is valid.
- The boiler target can refer to flow **or** return. Typed telemetry schema 2 on `state/boiler/telemetry_v2` uses `boiler_target_c` with unknown reference. The original schema-1 topic keeps `flow_target_c` present but unavailable/null, never a falsely named numeric target. Do not compare it with measured flow as a tracking error. Desired modulation is a setpoint. These readings cannot establish actual burner output or cycle duration.
- The backend simulation needs two observations with explicit `quality: "ok"`, at most ten minutes old and at most two minutes apart. The first valid unretained message selects the source separately for each role until the process restarts. A newer fault from that source clears the affected reading and stops simulated demand until valid readings recover. A replay cannot restore it. Local demo selections do not supply those observations. For existing Home Assistant publishers, plan a genuine observation heartbeat for both roles (for example 30–60 seconds) and explicit quality; do not generate a fresh timestamp for cached or unchanged historical observations. A change-only feed can legitimately stop simulation at the two-minute pair-skew threshold even if individual observations remain fresh. See the migration notes for legacy rejection labels.

Before upgrading, read the [0.2.2 migration checklist](../../docs/INSTALLATION.md#upgrade-to-022-preview). An existing add-on may retain its previous bus-enabled option; do not assume the new manifest defaults overwrite saved settings. The optional raw-byte logger is a separate short supervised preview, not a complete telegram sniffer or automatic parameter-discovery tool.

The separate `raw_capture` option requires `enable_bus: true`; leave it off during first installation. Follow the [supervised native byte-log checklist](../../docs/INSTALLATION.md#optional-supervised-native-byte-log-preview) for administrator-only ZIP export, storage checks, privacy, and stopping capture. Native rotation is a soft limit, not a disk quota.

For installations and rollback see [the repository installation guide](../../docs/INSTALLATION.md); for diagnostics and limitations see [architecture](../../docs/ARCHITECTURE.md) and [roadmap](../../docs/ROADMAP.md). The download offered by GitHub Actions is an entirely **offline demo HTML**, not a live monitor.

**Not yet field-tested on a production Home Assistant OS installation.** Do not remove your existing thermostat or use this application for safety-critical heating control.

## Passive decoder preview (0.2.3)

During an explicitly enabled, short supervised raw capture, an administrator can choose **Bekijk passieve decode** or **Download privé decode JSON** in the raw eBUS card. The former shows the last observed record per supported family in the current log only; the latter includes all recognized records from the current and optional previous files, with no assumed ordering across files. The decoder refuses malformed archives, sent-direction records, invalid CRC/ACK, unexpected widths, and oversized output. Unknown fields stay unknown. Neither view is a live measurement, MQTT sensor, boiler control, or confirmed physical meaning. No data leaves the add-on automatically. Keep raw logging disabled when finished, and continue using the existing working thermostat.
