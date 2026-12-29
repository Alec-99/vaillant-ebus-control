"""Safe launcher for the pinned ebusd executable.

No adapter is touched by default. Even with enable_bus=true, ebusd receives
--readonly: **no bus transmissions or active heating commands**.
"""
from __future__ import annotations
import logging
import os
from pathlib import Path
import subprocess
import time
from vaillant_control.settings import load_settings
from vaillant_control.supervisor import mqtt_broker
from vaillant_control.raw_evidence import RAW_LOG_PATH, NATIVE_ROTATION_KIB, prepare_capture


EBUSD = "/usr/local/bin/ebusd"
CONFIG_DIR = Path(__file__).parent / "ebusd_config"


def build_args(settings, broker):
    if not settings.enable_bus:
        return None
    args = [EBUSD, "--foreground", "--readonly", "--localhost", "--updatecheck=off",
            f"--device={settings.network_device}", f"--configpath={CONFIG_DIR}", "--pollinterval=0",
            "--mqtttopic=ebusd", "--mqttjson"]
    if settings.raw_capture is True:
        args += ["--lograwdata=bytes", f"--lograwdatafile={RAW_LOG_PATH}",
                 f"--lograwdatasize={NATIVE_ROTATION_KIB}"]
    # The static BAI profile needs neither device identification nor polling.
    if broker:
        args += [f"--mqtthost={broker.host}", f"--mqttport={broker.port}"]
        if broker.username:
            args.append(f"--mqttuser={broker.username}")
        if broker.password:
            args.append(f"--mqttpass={broker.password}")
    return args


def check_decoder_config(env):
    profile = CONFIG_DIR / "08.bai.csv"
    if not profile.is_file() or profile.stat().st_size == 0:
        raise ValueError(f"Missing or empty BAI decoder file {profile}")
    # The daemon's normal startup continues even if local CSV parsing fails.
    # --checkconfig exits after parsing, before opening any device.
    result = subprocess.run(
        [EBUSD, "--checkconfig", "--readonly", "--pollinterval=0", f"--configpath={CONFIG_DIR}"],
        env=env, timeout=10, check=False,
    )
    if result.returncode:
        raise ValueError(f"ebusd rejected BAI decoder configuration in {CONFIG_DIR}")


def idle():
    while True:
        time.sleep(60)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = load_settings()
    except (OSError, ValueError) as exc:
        logging.error("Bus monitoring disabled until add-on restart: invalid options (%s)", type(exc).__name__)
        idle()
        return
    if not settings.enable_bus:
        logging.warning("Bus connection DISABLED: enable_bus=false. No adapter access.")
        idle()
        return
    # ebusd parses EBUSD_* environment variables as additional CLI options.
    env = {key: value for key, value in os.environ.items() if not key.startswith("EBUSD_")}
    try:
        check_decoder_config(env)
        if settings.raw_capture is True:
            prepare_capture()
            os.umask(0o077)
            logging.warning("Opt-in supervised native byte-log preview enabled; rotation is a soft limit. Stop after a short test.")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        logging.error("Bus monitoring disabled until add-on restart: %s", exc)
        idle()
        return
    try:
        broker = mqtt_broker()
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        logging.error("MQTT discovery unavailable: %s", type(exc).__name__)
        broker = None
    args = build_args(settings, broker)
    # Credentials are command arguments; NEVER log args or child environment.
    logging.warning("Starting ebusd in STRICT --readonly monitor mode")
    os.execve(args[0], args, env)


if __name__ == "__main__":
    main()
