# Architecture and trust boundaries

```text
Home Assistant Supervisor / MQTT broker
      │ service credentials (server-side only)
      ├── Python monitor controller ── simulated climate state + cache telemetry
      │       └── optional ebusd (--readonly) → enhanced adapter (one owner only)
      └── read-only MQTT subscriber → bounded in-memory message queue
                                          │
                                  Ingress-only HTTP server
                                          │
                           Authenticated HA administrator browser
                           (status / diagnostics / events / SSE)
```

## Key boundaries

- The HA Ingress server handles static assets plus allowlisted GET routes. It refuses non-Supervisor-proxy connections, POSTs, unknown paths and arbitrary commands.
- The browser has no MQTT credentials and cannot publish raw broker commands.
- Only designated state and BAI topics enter the bounded MQTT viewer; this is not a general-purpose household MQTT explorer.
- Browser thermostat, curve, hysteresis and pump controls are simulations. The Python backend also computes demand as a simulated model but never emits physical SetMode.
- The bundled ebusd is optional and starts only with `enable_bus:true` and `--readonly`. A successful cached register read is labelled `cache_unverified`; the original bus telegram time is unknown.
- Runtime service credentials are requested from HA Supervisor; none should be committed, rendered to a browser or logged.

## Components

- `addons/vaillant-ebus-control/app/main.py`: simulated climate and MQTT status.
- `.../app/vaillant_control/telemetry.py`: typed allowlisted BAI cache decoding.
- `.../app/web_server.py`: Ingress read-only status, event stream and cache terminal.
- `.../webui/live_adapter.js`: same-origin Ingress browser client.
- `scripts/build_webui_standalone.py`: packages offline HTML without the live adapter.
- `scripts/check_public_release.py`: strict public source privacy audit.

See also [installation](INSTALLATION.md), [privacy](PRIVACY.md) and [roadmap](ROADMAP.md).

## Monitor data contracts

These changes concern the monitor-only 0.2.2 preview. The existing MQTT namespace is `vaillant_ebus/v1`. The migration adds only a read-only schema-2 telemetry topic; no new discovery controls, writable routes or bus operations are needed. All demand and flow requests are hypothetical. The fixed climate action `off` is a compatibility value. Physical action is unknown.

### Simulation inputs

The following synthetic example illustrates the body of `input/room`. The same shape applies to `input/outdoor`.

```json
{"source":"fixture.room","value_c":18.5,"observed_at":"2026-12-01T10:00:00Z","quality":"ok"}
```

- A source is a printable string of 1–128 characters without surrounding whitespace. The first good observation pins each role separately for the controller process lifetime, including reconnects. A restart forgets readings and pins. This is continuity checking, without sender authentication. MQTT discovery and local sliders supply no readings.
- Only a finite JSON number counts. Room accepts −20 through 60 °C and outdoor −50 through 60 °C. The optional `unit` must be `C` or `°C`. Send explicit `quality` equal to `ok`. Legacy omission no longer implies success. Omit other keys.
- Include a UTC offset or Z. Observation times are compared in UTC, including equivalent offsets. At acceptance and evaluation, age must be between −30 and 600 seconds inclusive. The two observations may be at most 120 seconds apart. This is a conservative simulation policy, independent of the heating model. A skewed pair can have individually valid scalars but cannot request heat.
- Ignore MQTT deliveries flagged retained, older or equal timestamps, source changes and out-of-window observations. Ignore unattributable malformed input. None renews an observation. The broker flag cannot identify every replay. An example attributable fault is `{"source":"fixture.room","observed_at":"2026-12-01T10:00:01Z","quality":"error"}`. A strictly newer, in-window report from the pinned source with bad or missing quality, invalid value, wrong unit or unexpected fields advances the timestamp and invalidates the role. A nonfinite value in an otherwise attributable report counts as invalid. Only a strictly newer valid report from that source can recover the role.
- Invalidation or clock rollback clears affected readings and resets the demand latch and integral. The callback publishes the change, including empty retained payloads for unusable scalars and the simulated flow request. `handle` returns true for a publishable state change, including a fault. A one-second timer check between periodic batches also expires readings without extra cache reads. Blocking work and delivery failures can delay updates. Retained scalars alone have no expiry metadata.
- `state/runtime` retains the evaluation `timestamp`, adds per-role `sensors` with reason, observation time, age in seconds and expiry, and includes rejection counts by role and reason. Missing timestamps are null. A timestamp on a fault records the rejected observation, never a usable value. The Ingress status recomputes ages and suppresses an expired decision independently.

### BAI cache and migration

The passive profile defines the following synthetic decoder expectations. They do not establish the external daemon's actual output or equipment compatibility.

| Register | Accepted layout | Interpretation |
| --- | --- | --- |
| `FlowTemp` | `36.25;ok` | First field is flow temperature |
| `ReturnTemp` | `31.50;65000;ok` | First field is return temperature. The unsigned 16-bit middle field is a mirror |
| `FlowTempDesired` | `39.00` | Boiler target with unknown flow or return reference |
| Other single-field registers | One validated value | The previous synthetic `;ok` suffix remains accepted on single-field rows |

Flow and return require the exact status token `ok` or `0`. The profile maps `circuit` or `85` and `cutoff` or `170` to faults. Missing, truncated, extra or unknown tokens fail closed. Replies are bounded, single-line and strictly decoded. A missing cache response is unavailable. Invalid results have a null value and a reason, never a numeric terminal result or flat entry. Known tokens are preserved in `raw_status`. Only bounded numeric temperature fields with recognized tokens can be preserved in `raw_reply` as evidence. Consumers must read `value` together with `quality`, never extract numbers from evidence.

The original retained `state/boiler/telemetry` topic continues to carry the old **schema 1** shape, projected from the same batch. All original field names remain. `flow_target_c` is deliberately `null` with `quality: "unavailable"` (or `disabled` when the bus is off): there is no verified flow-only target. Legacy clients must handle that null; the previous numeric behavior cannot safely be preserved. The new retained `state/boiler/telemetry_v2` topic carries **schema 2**. Migrate to `measurements.boiler_target_c` and check `target_reference`, currently always `unknown`. The unretained `state/boiler/diagnostics` compatibility map keeps register names including `FlowTempDesired` and string values. It cannot convey freshness. Schema 1 and schema 2 are published from the same passive query batch; no additional cache read is made.

Ingress accepts only fresh non-retained schema-2 telemetry on the new topic; the original MQTT topic remains bounded receipt history and cannot renew schema-2 timing or influence demand. REST `api/v1/status` retains `telemetry` as a schema-1 projection of the eligible validated batch and adds `telemetry_v2` for new clients. Both become null together if eligibility is lost. The new frontend displays only schema 2; no downgrade fallback. Old daemon/add-on builds lacking the new topic cannot supply new live status; upgrade both producer and UI together and keep the earlier build for rollback. The legacy disabled projection has `read_at: null` because no query occurred.

### Existing Home Assistant publisher migration (not applied)

Review existing publisher templates and consumers before upgrading: the previous parser treated omitted quality as `ok`. The stricter parser **does not** treat omitted quality, a missing/invalid timestamp, or an old or equal observation as a new observation. Runtime rejection counters distinguish `<role>-missing-quality`, `<role>-timestamp`, `<role>-age`, and `<role>-replay`. A newer, attributable missing-quality observation from the pinned source invalidates that role and resets simulation rather than becoming valid. A stale or replayed message cannot renew the current observation, recover a fault or initiate demand. Unpinned incomplete messages do not select a source. Missing-quality detection remains subordinate to identity, time and replay checks; one report may be rejected for its earliest failure.

Provide a stable source and explicit `quality: "ok"` only for actually valid sensor observations. A suitable future publisher can collect genuinely current observations from both roles on a 30–60 second cadence, with an observation time and timezone, and no retained-only messages. Do not copy stale HA `last_changed`/cached values and stamp them with receipt time; a new observation must genuinely be established. If the hardware/integration cannot provide current observations, leave simulation unavailable. A change-only stream can yield a fresh room observation and an individually fresh outdoor observation more than 120 seconds apart, causing `sensor-pair-skew` and no simulated flow. That restriction is intentional and is not relaxed for legacy feeds. Physical defaults, bus control and thermostat authority remain unchanged. No Home Assistant automation has been modified here.

`sampled_at` and `completed_at` bound the batch. Each `read_at` is a separate query start or null when disabled. Physical `observed_at` remains null and freshness flags remain false even on `cache_unverified` success. Do not infer simultaneous measurements, synchronized deltas, cycling, physical modulation or an active controller from a batch.

### Ingress acceptance and timing

Structured messages require strict UTF-8, at most 8192 bytes, a JSON object with unique keys, at most 32 keys per object and depth at most six. Arrays, nonfinite numbers and invalid Unicode cannot enter status. The bridge checks monitor flags, configured bus state, timestamps, role validity, field identity, units, value ranges and quality combinations. Rejections use bounded reason names. Raw inputs are never logged by these validators. The separate allowlisted debugger retains bounded previews, including rejected and retained messages, as receipt history.

`mqtt_connected` describes the viewer. `controller_availability` is the latest producer claim. `producer_ready` additionally needs a fresh, accepted non-retained runtime report. The two reports expire independently after twice the configured poll interval, 60 seconds by default, measured from evaluation or batch start. Future and non-increasing timestamps are rejected. `received_age_s` measures receipt of the availability statement and accepted reports. `produced_age_s` measures time since evaluation and batch start. Other traffic updates only general receipt history. On silence, observation timing and the last evaluation time remain available as history.

Disabled, disconnected or offline status cannot expose current cache values. A missing or invalid runtime suppresses the batch. `decoder_ready` remains null because the launcher supplies no readiness signal. `cache_result` and `cache_value_count` describe the latest eligible batch. Status requests time out after four seconds in the browser. The view clears values on failure and expires them locally between requests.

### Optional native byte-log evidence preview

The pinned [ebusd 26.1 source](https://github.com/Alec-99/ebusd/tree/38db2d28bd5622cadb6078c1662c6f7da5cef891) supports `--lograwdata=bytes`, a fixed `--lograwdatafile` and `--lograwdatasize=4096` (KiB). The native [rotation code](https://github.com/Alec-99/ebusd/blob/38db2d28bd5622cadb6078c1662c6f7da5cef891/src/lib/utils/rotatefile.cpp) retains one `.old`; a failed rename can allow continued growth. It is a soft limit, not a hard disk quota or loss-accounting mechanism. `raw_capture: false` is independent of the existing bus option; true requires the validated explicit bus opt-in. No new bus poll, transmitter or commands. The native private file path is fixed. Startup checks ownership, private modes, regular files/single links, known filenames, existing size and free space; it does not delete old files or repair suspicious paths. Native monitor remains unchanged when raw capture is disabled.

`GET /api/v1/raw-capture/download` is an explicit no-query, read-only attachment (no POST or arbitrary filename). It requires exact Supervisor peer, a single trusted remote user ID and a single comma-separated groups header containing `system-admin`, plus opt-in. The current [Supervisor 2026.12.4 Ingress source](https://github.com/home-assistant/supervisor/blob/2026.12.4/supervisor/api/ingress.py) validates the session and `panel_admin`, strips incoming remote-user headers case-insensitively and sets the resolved identity/groups. [Supervisor 2026.12.4 group semantics](https://github.com/home-assistant/supervisor/blob/2026.12.4/supervisor/const.py) fold owner into `system-admin`. Missing/duplicate/unrecognized identity headers are denied. Only the exact Supervisor 2026.12.4 source target is verified; installed version must be manually confirmed before enabling the opt-in. Other or unknown versions require separate authorization review. This is not a minimum-version claim, and the actual authorization path still needs verification. There is no local or non-admin bypass. Values/IDs are not logged or returned as identity information.

The archive reads fixed files using non-following directory descriptors, rejects hard links/wrong ownership/modes/non-regular/oversized files, and verifies stable inode, size and timestamps across the two reads. Independent hard cap per file is 4096 KiB plus one 29-byte record; reject partial/malformed records and changes during the snapshot. One export at a time; the HTTP write has a bounded socket timeout. ZIP contains exact native bytes unchanged, optional separate `.old`, fixed manifest with per-file hashes/direction counts, source revision and export request receipt time (before file reads, not capture or completion); no arbitrary paths, interpreted parameters or inferred frames. Native timestamp is daemon-local wall clock, not a physical sample time; complete capture, drops and generation ordering are unknown. Opt-in and existing files do not prove the current native session started; startup failures and restarts can leave old files. See the [supervised capture checklist](INSTALLATION.md#optional-supervised-native-byte-log-preview). Actual HA, adapter and raw logging behavior remain unverified.

### Preview verification

The curated source candidate was verified offline on 29 December 2026 using Python 3.12, pytest and Node: **114 passed, six listener tests deselected, 22 subtests passed**. Integration tests were excluded. The existing strict public release allowlist/privacy checker passed, the add-on manifest and Docker version label matched 0.2.2, bus-disabled and empty-adapter defaults were unchanged, all 12 application Python files parsed, and the standalone offline HTML preview built. An independent Gitleaks scan passed on the preceding monitor-only source candidate; the exact integrated preview must pass a separate scan before publishing. Current add-on Docker build, listener/broker integration, real Home Assistant installation, publisher/consumer migration and physical adapter compatibility are not validated. Do not treat this as field acceptance or a production-ready upgrade. Independent privacy review and release approval remain necessary before publishing. No separate raw-frame decoding research, actual capture files or automatic parameter discovery are included in this preview.

## On-demand passive decoder preview

The original byte-log archive contract is reused; the Ingress server passes its in-memory stable snapshot to a standard-library decoder. Inputs are bounded, pinned and checked for ZIP path/member identity, byte count, SHA-256, native record format, RX-only direction, escaped CRC and complete command/response ACK structure. The parser does not join incomplete frames across log generations. Exact width and public type checks support only three families; Status01Evidence9 exposes the documented seven-byte prefix with an opaque legacy-state code and leaves the two-byte tail uninterpreted. Unknown and invalid types are null. Raw decoding is a separate evidence path; no changes to native ebusd configuration, cache telemetry, MQTT publication, heating simulation or physical control.

The fixed GET endpoints `/api/v1/raw-capture/decoded-preview` and `/api/v1/raw-capture/decoded` reuse the raw download opt-in, exact Supervisor Ingress administrator gate, stable private file snapshot, shared single-export semaphore and no-store policy. No caller-supplied paths or query selectors. Preview shows only the final accepted record in the current file per family, never a global latest sample. Full JSON output is capped at 16 MiB and 10,000 observations; the previous native log is separate. Receipt timestamps are daemon-local and not synchronized physical times. No automated scheduled decode, write-back, persistence or network upload.
