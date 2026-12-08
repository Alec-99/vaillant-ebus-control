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

## Optional passive bus connection (0.2.1; field validation pending)

Only attempt this after backing up the known working ebusd configuration. Stop the original ebusd add-on and turn off its automatic restart/watchdog so that **only one** process accesses the adapter. Configure `enable_bus: true` and your enhanced TCP adapter address in local Home Assistant settings (for example `enh:192.0.2.10:9999`, documentation-only address). **Never commit the actual address to GitHub**.

The bundled ebusd validates its local BAI HW7401 decoder before opening the adapter. It runs with `--readonly`, no active scan, `--pollinterval=0` and `--localhost`. Some diagnostics may stay unavailable until other devices exchange matching frames. A cached value is not proof of a fresh physical measurement. Check logs for decoder validation, connection state and actual recognized BAI traffic; MQTT connected by itself does not prove boiler data.

The 0.2.1 path passed an isolated enhanced-adapter simulation, **not** a real heating-system test. Leave the existing physical thermostat installed and do not rely on the add-on for heat or safety functions.

## Rollback

Stop the new monitor app. If you had intentionally transferred adapter ownership, restore the prior ebusd service and its original settings before starting it. Verify that the physical thermostat, heating and hot-water functions remain normal. If you did not enable the bus, stopping the monitor app does not require changing the old ebusd installation.

## Known limitations

- Basic Ingress operation has been observed on an HA installation, but 0.2.1's real adapter/boiler monitoring and decoder compatibility remain unverified; CI uses a disposable broker, mocked Supervisor and simulated adapter.
- The UI has a separate offline HTML preview, which displays demonstration values, not live device telemetry.
- No physical control API, native eBUS writes or general command shell exists.
- Building the image from source may take time and require significant CPU/memory.
