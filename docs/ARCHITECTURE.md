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

### Preview verification

The curated source candidate was verified offline on 29 December 2026 using Python 3.12, pytest and Node: **99 passed, six listener tests deselected**. Integration tests were excluded. The existing strict public release allowlist/privacy checker passed, the add-on manifest and Docker version label matched 0.2.2, bus-disabled and empty-adapter defaults were unchanged, all 11 application Python files parsed, and the standalone offline HTML preview built. The independent Gitleaks scan was not run (tool unavailable); current add-on Docker build, listener/broker integration, real Home Assistant installation, publisher/consumer migration and physical adapter compatibility are not validated. Do not treat this as field acceptance or a production-ready upgrade. Independent privacy review and release approval remain necessary before publishing. No raw-capture research files or automatic parameter discovery are included in this preview.
