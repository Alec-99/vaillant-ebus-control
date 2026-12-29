# Install and roll back

**Experimental software. Never remove a working thermostat or alter boiler safety settings based on this app.**

## Requirements

- Supported Supervisor-based Home Assistant installation, with the Apps/add-on store.
- MQTT broker service available to Supervisor.
- A platform listed in the add-on manifest (amd64 or aarch64).
- Network to fetch the pinned ebusd source during the local Docker build.

## Install the public app

1. Make a Home Assistant backup and document your current ebusd configuration.
2. In Home Assistant, open **Settings → Apps** (or **Settings → Add-ons**, depending on your version), locate the repository management menu and add `https://github.com/Alec-99/vaillant-ebus-control`.
3. Reload repositories, select **Vaillant eBUS Control (monitor-only)** and install the app.
4. **Keep `enable_bus: false` and `network_device: ""` for your first start.** This must not open the physical eBUS adapter.
5. Start the app and use **Open Web UI** (Home Assistant Ingress). Check MQTT connectivity and the monitor-only status. The UI's climate settings are simulations, not real boiler settings.
6. Confirm that your existing thermostat and ebusd setup continue operating normally. Keep the old ebusd add-on and this new app from sharing the same physical adapter.

## Upgrade to 0.2.2 preview

This version adds conservative monitor validation, not new boiler control or raw telegram capture. It preserves the namespace and schema-1 field names, but it does **not** preserve every previous value. The field/device acceptance, current image build and actual HA broker/adapter checks remain outstanding. Do not depend on these fields for heating control or safety.

1. Record your currently installed monitor version and create a Home Assistant backup that includes that add-on, its options and data. Confirm you have a known working previous version available to restore; do not assume the store offers downgrade automatically. Keep your physical thermostat and existing working ebusd configuration in place.
2. Before updating an existing monitor, stop it and set its options locally to `enable_bus: false` and an empty `network_device`. An update may retain old options; new default values do not guarantee a disabled bus on an existing installation. Do not transfer adapter ownership for this first validation.
3. Check any Home Assistant automation or template that consumes `state/boiler/telemetry`, `api/v1/status`, or the simulated room/outdoor inputs before changing the version. If reliance or compatibility is unknown, defer the upgrade. The old schema-1 `flow_target_c` now remains present but null/unavailable (disabled when the bus is off); schema 2 adds `boiler_target_c` with `target_reference: unknown`. Do not reinterpret it as a flow measurement or setpoint. The raw register compatibility map is unchanged but has no verified freshness.
4. Existing `input/room` and `input/outdoor` publishers must provide a stable source, genuine observation timestamp with timezone, finite reading and explicit `quality: "ok"`; old omitted-quality or retained-only messages no longer count as valid. Read the [detailed data contract](ARCHITECTURE.md#monitor-data-contracts). If the provenance of a reading is unknown, leave the simulation unavailable; do not refresh historical data by changing its timestamp. Do not change any existing heating automation just to make this preview show a value.
5. After a successful preview image install, start only in bus-disabled mode first. Check that the Ingress monitor labels simulations, unknown physical freshness and missing producer data correctly, and that your existing heating system is unaffected. No new passive capture, decoder or control operation is part of this check. Actual passive adapter validation is a separate, read-only experiment after reviewing the preceding checklist and obtaining operator agreement.
6. If startup, MQTT compatibility, display quality or existing consumer behavior is wrong, stop the preview. Restore the previous backed-up add-on version/options/data using Home Assistant's documented backup restore rather than trying to overwrite data with new defaults. Leave its bus disabled until you have confirmed the intended ownership of the adapter. If you did not transfer adapter ownership, leave the existing ebusd and thermostat untouched.

## Optional passive bus connection (inherited 0.2.1; field validation pending)

Only attempt this after backing up the known working ebusd configuration. Stop the original ebusd add-on and turn off its automatic restart/watchdog so that **only one** process accesses the adapter. Configure `enable_bus: true` and your enhanced TCP adapter address in local Home Assistant settings (for example `enh:192.0.2.10:9999`, documentation-only address). **Never commit the actual address to GitHub**.

The bundled ebusd validates its local BAI HW7401 decoder before opening the adapter. It runs with `--readonly`, no active scan, `--pollinterval=0` and `--localhost`. Some diagnostics may stay unavailable until other devices exchange matching frames. A cached value is not proof of a fresh physical measurement. Check logs for decoder validation, connection state and actual recognized BAI traffic; MQTT connected by itself does not prove boiler data.

The 0.2.1 path passed an isolated enhanced-adapter simulation, **not** a real heating-system test. Leave the existing physical thermostat installed and do not rely on the add-on for heat or safety functions.

## Rollback

Stop the new monitor app. If you had intentionally transferred adapter ownership, restore the prior ebusd service and its original settings before starting it. Verify that the physical thermostat, heating and hot-water functions remain normal. If you did not enable the bus, stopping the monitor app does not require changing the old ebusd installation.

## Known limitations

- Basic Ingress operation was observed on an earlier HA installation. The inherited 0.2.1 adapter/boiler monitoring, current 0.2.2 add-on image, actual HA migration behavior and decoder compatibility remain unverified; previous CI used a disposable broker, mocked Supervisor and simulated adapter.
- The UI has a separate offline HTML preview, which displays demonstration values, not live device telemetry.
- No physical control API, native eBUS writes or general command shell exists.
- Building the image from source may take time and require significant CPU/memory.
