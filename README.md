# Vaillant eBUS Monitor for Home Assistant

> **Experimental, monitor-only Home Assistant app (v0.2.3).** No physical heating commands. Not yet validated on a production Home Assistant OS / Vaillant installation.

An open-source Home Assistant add-on for reading cached diagnostics from Vaillant eBUS heating systems, viewing allowed MQTT status messages and exploring simulated thermostat and heating-curve strategies.

**This is not a replacement for a functioning room thermostat, boiler safety system or heating controller.**

## What is included

- Home Assistant Ingress WebUI with eight tabs: overview, thermostat simulation, heating curve / timeline simulation, diagnostics, events, MQTT debugger, a restricted ebusd cache terminal and settings.
- A Python monitor service that publishes a simulated climate entity and read-only typed BAI cache telemetry to MQTT.
- An optional pinned ebusd 26.1 build using strict `--readonly` and an explicitly configured enhanced network adapter.
- Optional native eBUS byte-log evidence export for **short supervised read-only experiments**, off by default. Not a complete or loss-accounted hardware sniffer.
- A bounded, allowlisted MQTT status stream. Browser clients do not receive MQTT credentials.
- Offline standalone HTML preview built by GitHub Actions, **with no backend or device connection**.
- Automated unit tests, an isolated broker / Supervisor integration smoke test, and a privacy gate.

## Safety first

| Capability | v0.2.3 |
| --- | --- |
| View MQTT diagnostic status through Ingress | Yes, if broker available |
| Run heating-curve simulations | Yes, **demo only** |
| Read cached BAI diagnostics | Optional, after explicitly enabling the bus |
| Download native byte-log evidence | Optional, administrator only, short supervised test |
| eBUS active scan or write / SetMode | **Not available** |
| Physical pump / burner control | **Not available** |
| Arbitrary shell terminal | **Not available** |
| Tested on production Home Assistant OS | **No** |

**Defaults: `enable_bus: false`, `raw_capture: false`.** Installing with defaults does not connect to any eBUS adapter. It still communicates with the Home Assistant MQTT broker, publishes simulated statuses / discovery and can persist simulated setpoints. To connect an adapter later, ensure your previous ebusd instance is stopped first; never connect two instances to the same physical adapter. Continue using your existing thermostat.

Cached measurements may be **old**: the original eBUS telegram timestamp is not available, and quality is intentionally marked `cache_unverified`. The add-on must not be used to make safety-critical or autonomous boiler decisions.

## Passive decode (0.2.3 preview)

When the existing supervised raw-capture option is explicitly enabled, an administrator can use **Bekijk passieve decode** to inspect historical decoded observations from the current log or **Download privé decode JSON** to export all supported complete observations plus quality counts. This decodes a bounded stable snapshot locally and on demand; no additional eBUS telegrams, MQTT publication, field activation, model inference or cloud upload. Only three exact source layouts are recognized: Status01Evidence9, Status02 and DateTime. Unknown bytes or types stay unknown; the final two Status01 bytes are not interpreted. Source clocks are not physical observation times. This preview is not a new live sensor or a control feature. Keep the existing thermostat and capture disabled by default.

## Monitor data changes (0.2.2 preview)

Each simulated room and outdoor reading now needs an explicit `quality` of `ok`, an observation time with a time zone and a stable source. The monitor ignores retained deliveries. A newer fault from the selected source clears that reading and simulated demand. Ingress hides expired decisions and cache values when the producer goes quiet.

**Compatibility migration.** The original telemetry topic and REST `telemetry` field remain schema 1 with all original field names; `flow_target_c` is intentionally null/unavailable (disabled when the bus is off). New clients use `state/boiler/telemetry_v2` and REST `telemetry_v2`, reading `boiler_target_c` with `target_reference: "unknown"`. The target could refer to flow or return. The flat diagnostics topic retains the original register names. See the [input and telemetry contracts](docs/ARCHITECTURE.md#monitor-data-contracts) for timing limits, migration and offline checks.

## Inherited passive monitoring update (0.2.1)

This release repairs the bundled ebusd startup when the bus is explicitly enabled. A pinned, locally bundled Vaillant BAI HW7401 passive decoder is validated before connecting to the adapter. Daemon polling is disabled and `--readonly` stays mandatory. Decoder data may remain unavailable until another participant sends matching telegrams; no active device identification is performed. **Only a simulated adapter was used to validate this correction.** See the [installation and rollback instructions](docs/INSTALLATION.md) before switching from an existing ebusd installation.

## Optional native byte-log evidence

See the [supervised capture checklist](docs/INSTALLATION.md#optional-supervised-native-byte-log-preview) before enabling the separate opt-in. The native limit is **soft**, not a verified hard disk quota; stop after a short supervised test, download only from the administrator Ingress UI, and keep the resulting private ZIP local. The add-on does not infer frame boundaries or automatically decode unknown parameters.

## Installation

This remains a monitor-only preview. Before upgrading an existing installation, review the [0.2.2 migration and rollback checklist](docs/INSTALLATION.md#upgrade-to-022-preview). The legacy target numeric behavior intentionally changes; existing publishers and consumers must be reviewed before the upgrade.

For public installations, add this GitHub URL to the Home Assistant **Apps / Add-on repository** list and select *Vaillant eBUS Control (monitor-only)*. Follow the [installation and rollback guide](docs/INSTALLATION.md) before starting. First boot: keep `enable_bus: false` and `raw_capture: false` and verify MQTT and Ingress. Do not migrate the bus adapter until explicitly ready for a separate read-only experiment.

Home Assistant needs a supported Supervisor environment (Home Assistant OS / Supervised) and an MQTT broker service. The application image is built locally during installation; large downloads and compilation are expected.

## Resources

- [Installation and rollback](docs/INSTALLATION.md)
- [Architecture and security boundaries](docs/ARCHITECTURE.md)
- [Public roadmap and limitations](docs/ROADMAP.md)
- [Privacy and data provenance](docs/PRIVACY.md)
- [License, attribution and third-party software](docs/LICENSES.md)
- [Contributing](CONTRIBUTING.md), [security reports](SECURITY.md) and [changelog](CHANGELOG.md)

## Development and releases

This public repository is a **curated, independently versioned distribution**. Development and detailed research take place in a maintainer-controlled private workspace because they contain real device logs and installation data. Only explicitly reviewed, sanitized, tested releases are published here. Public issues and contributions are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).

**No personal captures, installation-specific addresses or user secrets are bundled in this repository. Optional native byte-log capture records raw symbols as observed by the pinned daemon, not verified complete telegrams. Separate passive-frame analysis, new parameter decoding and LLM integration remain research-only.** If you find a privacy or security issue, please report it privately rather than including sensitive content in an issue.

## License

Original project source is provided under **GPL-3.0-only**. [ebusd](https://github.com/john30/ebusd) is separate third-party GPL software built from a pinned public source commit. See [LICENSE](LICENSE) and [license notices](docs/LICENSES.md). Not affiliated with Vaillant, Home Assistant or the ebusd maintainers.
