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
4. **Keep `enable_bus: false`, `raw_capture: false` and `network_device: ""` for your first start.** This must not open the physical eBUS adapter.
5. Start the app and use **Open Web UI** (Home Assistant Ingress). Check MQTT connectivity and the monitor-only status. The UI's climate settings are simulations, not real boiler settings.
6. Confirm that your existing thermostat and ebusd setup continue operating normally. Keep the old ebusd add-on and this new app from sharing the same physical adapter.

## Upgrade to 0.2.2 preview

This version adds conservative monitor validation and a separate default-off native byte-log preview, not new boiler control or a verified complete telegram sniffer. It preserves the namespace and schema-1 field names, but it does **not** preserve every previous value. The field/device acceptance, current image build and actual HA broker/adapter checks remain outstanding. Do not depend on these fields for heating control or safety.

1. Record your currently installed monitor version and create a Home Assistant backup that includes that add-on, its options and data. Confirm you have a known working previous version available to restore; do not assume the store offers downgrade automatically. Keep your physical thermostat and existing working ebusd configuration in place.
2. Before updating an existing monitor, stop it and set its options locally to `enable_bus: false`, `raw_capture: false` and an empty `network_device`. An update may retain old options; new default values do not guarantee a disabled bus on an existing installation. Do not transfer adapter ownership for this first validation.
3. Check any Home Assistant automation or template that consumes `state/boiler/telemetry`, `api/v1/status`, or the simulated room/outdoor inputs before changing the version. If reliance or compatibility is unknown, defer the upgrade. The old schema-1 `flow_target_c` now remains present but null/unavailable (disabled when the bus is off); schema 2 adds `boiler_target_c` with `target_reference: unknown`. Do not reinterpret it as a flow measurement or setpoint. The raw register compatibility map is unchanged but has no verified freshness.
4. Existing `input/room` and `input/outdoor` publishers must provide a stable source, genuine observation timestamp with timezone, finite reading and explicit `quality: "ok"`; old omitted-quality or retained-only messages no longer count as valid. Read the [detailed data contract](ARCHITECTURE.md#monitor-data-contracts). If the provenance of a reading is unknown, leave the simulation unavailable; do not refresh historical data by changing its timestamp. Do not change any existing heating automation just to make this preview show a value.
5. After a successful preview image install, start only in bus-disabled mode first. Check that the Ingress monitor labels simulations, unknown physical freshness and missing producer data correctly, and that your existing heating system is unaffected. No raw capture, decoder change or control operation is part of this first check. Actual passive adapter validation is a separate, read-only experiment after reviewing the preceding checklist and obtaining operator agreement.
6. If startup, MQTT compatibility, display quality or existing consumer behavior is wrong, stop the preview. Restore the previous backed-up add-on version/options/data using Home Assistant's documented backup restore rather than trying to overwrite data with new defaults. Leave its bus disabled until you have confirmed the intended ownership of the adapter. If you did not transfer adapter ownership, leave the existing ebusd and thermostat untouched.

## Optional passive bus connection (inherited 0.2.1; field validation pending)

Only attempt this after backing up the known working ebusd configuration. Stop the original ebusd add-on and turn off its automatic restart/watchdog so that **only one** process accesses the adapter. Configure `enable_bus: true` and your enhanced TCP adapter address in local Home Assistant settings (for example `enh:192.0.2.10:9999`, documentation-only address). **Never commit the actual address to GitHub**.

The bundled ebusd validates its local BAI HW7401 decoder before opening the adapter. It runs with `--readonly`, no active scan, `--pollinterval=0` and `--localhost`. Some diagnostics may stay unavailable until other devices exchange matching frames. A cached value is not proof of a fresh physical measurement. Check logs for decoder validation, connection state and actual recognized BAI traffic; MQTT connected by itself does not prove boiler data.

The 0.2.1 path passed an isolated enhanced-adapter simulation, **not** a real heating-system test. Leave the existing physical thermostat installed and do not rely on the add-on for heat or safety functions.

## Optional supervised native byte-log preview

Only after the bus-disabled installation and a separate operator-approved passive adapter check have succeeded, consider a **short, attended** capture. Keep the existing thermostat in charge. The existing read-only bus monitoring requirements above still apply; do not share the adapter with another process. Before enabling raw capture or export, manually verify that the installed Home Assistant Supervisor is the targeted [2026.12.4 release](https://github.com/home-assistant/supervisor/releases/tag/2026.12.4), whose source performs server-side administrator Ingress enforcement and filters incoming remote-user headers. This is the verified source target, not a minimum-version or later-version compatibility claim. Any other/unknown Supervisor version requires separate authorization review; leave capture disabled. The actual installation and authorization behavior has not been field-tested; if uncertain, leave capture disabled.

1. Review available add-on storage and privacy implications, including Home Assistant backups. The private directory `/data/raw-ebus-preview` must be safely owned, with mode 0700, and any existing fixed files must be owned, regular, single-link, mode 0600 and within the export bound. Startup checks at least 64 MiB free, which is **not a run-time space guarantee**. The first run may create the directory; unexpected contents, unsafe permissions or insufficient space fail closed. No unrelated data is deleted or permission changes forced.
2. Only when ready for the separate read-only bus experiment, explicitly set the existing `enable_bus: true` and `raw_capture: true` together in add-on options, and restart the add-on. The logger adds only the three pinned ebusd byte-log flags; no scanning, polling or heating commands are added. Check the existing monitor startup and storage status. Do not start an unattended capture or automatically restart the capture watchdog after a failure.
3. Keep the run short (for example 30–60 seconds), check storage, and do not leave it running overnight. The native daemon targets 4096 KiB per file but can exceed that if rotation fails. It keeps only the current file and one previous `.old` rotation. The export independently refuses oversized or changing files; it is **not** a disk quota. Stop the add-on promptly if any storage/daemon issue occurs.
4. Open **Diagnostiek → Ruwe eBUS-bytegegevens → Download privé ZIP** through the authenticated administrator Ingress panel while the opt-in is still enabled. Confirm the explicit download. A successful export contains the exact native current bytes, optional `.old` file and a manifest with hashes, counts and limitations. Opt-in and existing files do not establish that the current capture started; startup failure or restart may leave earlier native files, with generation and ordering unknown. The archive receipt timestamp records the request before reading the files, not physical measurement or completion. A missing, partial, changing or oversized snapshot is rejected; no partial ZIP is substituted. Retry only while the short supervised capture remains within safe bounds. If the Supervisor cannot establish the exact administrator identity, access is denied and there is no direct/local URL bypass.
5. After downloading, stop the add-on promptly. Set `raw_capture: false` before any restart; set `enable_bus: false` as well if finishing the bus experiment. Disabling capture does not erase existing private files, and re-enabling or restarting the native logger can truncate the current file or overwrite `.old`. Retain the downloaded archive privately if needed, review local backup retention, and do not attach raw data to public issues. There is no automatic cloud upload, decoder generation or cleanup endpoint.

This records native ebusd symbol callbacks with daemon-local wall-clock time, direction and byte values. It cannot establish complete traffic, physical telegram timestamps, frame boundaries, source/destination decoding, valid checksums, loss counts or actual parameter meanings. It is not a general-purpose electrical sniffer. The returned `>` records, if any, are preserved as emitted by the daemon and are unexpected in monitor mode. The add-on has not been validated against actual raw adapter data; a valid synthetic archive does not prove real capture compatibility.

## Rollback

Stop the new monitor app. If you had intentionally transferred adapter ownership, restore the prior ebusd service and its original settings before starting it. Verify that the physical thermostat, heating and hot-water functions remain normal. If you did not enable the bus, stopping the monitor app does not require changing the old ebusd installation.

## Known limitations

- Basic Ingress operation was observed on an earlier HA installation. The inherited 0.2.1 adapter/boiler monitoring, current 0.2.2 add-on image, actual HA migration behavior and decoder compatibility remain unverified; previous CI used a disposable broker, mocked Supervisor and simulated adapter.
- The UI has a separate offline HTML preview, which displays demonstration values, not live device telemetry.
- No physical control API, native eBUS writes or general command shell exists.
- Building the image from source may take time and require significant CPU/memory.

## Optional passive decode preview (0.2.3)

Follow the supervised native byte-log checklist above first. The release preserves the same disabled defaults, storage bounds, Ingress administrator requirement and rollback precautions as 0.2.2. Check saved options on upgrade; the existing thermostat remains in charge. Neither preview nor download is required for normal monitoring.

1. During a short opted-in capture, open the raw eBUS card and click **Bekijk passieve decode**. Confirm that you want to view private historical observations. No requests are issued to the physical boiler.
2. The current log's last accepted record per recognized family is shown alongside counts. Nulls, unknown fields and physical-accuracy flags are deliberate. A 409 means the stable snapshot or strict decoder was refused (including any sent-direction record). No partial decoded data is returned for archive-level refusal.
3. Click **Download privé decode JSON** to save all accepted observations from a stable snapshot. Raw ZIP download is unchanged; independent requests may capture different native files or positions. Compare native-file digests, not just timestamps. Keep both files private.
4. Disable raw capture when finished. Do not remove the proven thermostat or wire decoded values into automation.
