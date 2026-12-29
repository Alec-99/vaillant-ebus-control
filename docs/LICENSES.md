# Licensing and acknowledgements

## Project source

Unless otherwise noted, the original Vaillant eBUS Monitor add-on, UI, test and script code in this distribution is licensed under **GNU GPL version 3 only (GPL-3.0-only)**. See [LICENSE](../LICENSE) for the complete license text. Copyright © 2026 Alec-99 and contributors.

## Separate third-party components

- [ebusd](https://github.com/john30/ebusd), by its own authors, is licensed under **GPL-3.0**. This add-on compiles a version pinned in [build/ebusd-source.lock](../build/ebusd-source.lock) from a [public source fork](https://github.com/Alec-99/ebusd). The Docker build preserves the original ebusd LICENSE at `/usr/share/licenses/ebusd/LICENSE`. This project does not claim original authorship of ebusd.
- The bundled `addons/vaillant-ebus-control/app/ebusd_config/08.bai.csv` is an adapted passive Vaillant BAI decoder from the [GPLv3 ebusd configuration source](https://github.com/john30/ebusd-configuration/tree/a6c2904f999d4139b6dffc6931cb7758d510721f). It is derived from the [published BAI HW7401 definitions](https://github.com/eBUS/ebus.github.io/blob/8f6e45a67c9e02ffb21be0479d2c71dddf4f1143/en/vaillant/bai.308523.inc). The conversion narrows the rows to eight monitor-only passive fields and adapts the message direction; the original copyright and GPL terms remain applicable.
- [Home Assistant base images](https://github.com/home-assistant) have their respective upstream licenses.
- [paho-mqtt](https://github.com/eclipse-paho/paho.mqtt.python) and other build/runtime dependencies remain under their respective licenses. Consult the upstream package notices when redistributing full container images.
- Vaillant and Home Assistant are trademarks of their respective owners. No manufacturer endorsement or official integration is claimed.

Keep all third-party copyright notices and source availability information when distributing modified builds or binaries.

The original Python passive evidence decoder implements public eBUS framing/CRC and documented Vaillant profile field encodings; it neither embeds household capture records nor republishes any full upstream profile. See the pinned [ebusd symbol implementation](https://github.com/Alec-99/ebusd/blob/38db2d28bd5622cadb6078c1662c6f7da5cef891/src/lib/ebus/symbol.cpp) and [public Vaillant profile](https://github.com/eBUS/ebus.github.io/blob/8f6e45a67c9e02ffb21be0479d2c71dddf4f1143/en/vaillant/08.bai.csv). The decoder code and wholly synthetic fixtures are covered by this project's GPL-3.0-only license.
