#!/usr/bin/env python3
"""End-to-end runtime smoke test: real s6 image + broker + mocked Supervisor.

Requires Docker (Linux host networking), paho-mqtt 2.1 and the built image.
Only loopback mock services are used. No physical adapter or HA access.
CI runs this script ONLY after Docker has built the combined app image.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
from socketserver import BaseRequestHandler, TCPServer
import subprocess
import tempfile
import threading
import time
import uuid

import paho.mqtt.client as mqtt


PREFIX = "vaillant_ebus/v1"
DISCOVERY = "homeassistant/climate/vaillant_ebus_virtual/config"
TELEMETRY = PREFIX + "/state/boiler/telemetry"
BAI_REGISTERS = {
    "FlowTemp", "ReturnTemp", "FlowTempDesired", "Flame", "WP",
    "Statenumber", "ModulationDesired", "RemainingBoilerblocktime",
}


def run(*args: str, timeout: int = 30, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(args, text=True, capture_output=True, timeout=timeout, check=check)


def await_tcp(port: int, *, timeout: float = 25) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.25)
    raise AssertionError(f"Service port {port} not listening after {timeout}s")


class Inbox:
    def __init__(self) -> None:
        self.items: list[tuple[str, str]] = []
        self.condition = threading.Condition()

    def add(self, topic: str, payload: str) -> None:
        with self.condition:
            self.items.append((topic, payload))
            self.condition.notify_all()

    def size(self) -> int:
        with self.condition:
            return len(self.items)

    def wait(self, topic: str, predicate=lambda text: True, *, since: int = 0,
             timeout: float = 35.0) -> str:
        end = time.monotonic() + timeout
        with self.condition:
            while True:
                for key, content in self.items[since:]:
                    if key == topic and predicate(content):
                        return content
                remain = end - time.monotonic()
                if remain <= 0:
                    seen = self.items[-12:]
                    raise AssertionError(f"Expected {topic} predicate after index {since}; last messages={seen}")
                self.condition.wait(min(remain, 1.0))


class MockSupervisor(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path != "/services/mqtt":
            self.send_error(404)
            return
        if self.headers.get("Authorization") != "Bearer ci-test-token":
            self.send_error(403)
            return
        body = json.dumps({"result": "ok", "data": {
            "host": "127.0.0.1", "port": 1883, "ssl": False,
            "username": "", "password": ""
        }}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


def start_mock_supervisor() -> tuple[ThreadingHTTPServer, threading.Thread]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockSupervisor)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    return server, worker


def enhanced_received(symbols: bytes) -> bytes:
    return bytes(byte for symbol in symbols
                 for byte in (0xC4 | (symbol >> 6), 0x80 | (symbol & 0x3F)))


class MockEnhancedAdapter(BaseRequestHandler):
    def handle(self) -> None:
        self.server.connections += 1
        self.request.settimeout(0.1)
        # Synthetic BAI FlowTemp read by another master, with CRCs and ACKs.
        # D2C value 0x0200 = 32 °C, sensor status 0 = ok.
        frame = bytes.fromhex("aa 10 08 b5 09 03 0d 18 00 a6 00 03 00 02 00 4f 00 aa")
        try:
            while True:
                try:
                    data = self.request.recv(1024)
                except TimeoutError:
                    data = None
                if data == b"":
                    return
                if data:
                    self.server.outbound.extend(data)
                    if self.server.outbound == b"\xc0\x81":  # enhanced INIT, adapter-local
                        self.request.sendall(b"\xc0\x80")  # reset reply, no extra features
                if self.server.send_telegram.is_set():
                    # Let ebusd's MQTT update window close after the single exchange.
                    self.server.send_telegram.clear()
                    self.request.sendall(enhanced_received(frame))
                else:
                    self.request.sendall(enhanced_received(b"\xaa"))
        except (BrokenPipeError, ConnectionResetError):
            return


def daemon_command(app_name: str, command: str) -> str:
    result = run("docker", "exec", app_name, "/opt/venv/bin/python", "-c", """
import socket
import sys

with socket.create_connection(("127.0.0.1", 8888), timeout=2) as connection:
    connection.sendall((sys.argv[1] + "\\n").encode())
    with connection.makefile() as stream:
        for line in stream:
            if line == "\\n":
                break
            print(line, end="")
""", command)
    return result.stdout.strip()


def wait_for_log(app_name: str, message: str, *, forbidden: tuple[str, ...] = ()) -> str:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        result = run("docker", "logs", app_name)
        logs = result.stdout + result.stderr
        assert all(text not in logs for text in forbidden), logs
        if message in logs:
            return logs
        time.sleep(0.25)
    raise AssertionError(f"Expected log message {message!r}")


def expect_unavailable(inbox: Inbox, since: int) -> None:
    def all_unavailable(text: str) -> bool:
        snapshot = json.loads(text)
        return (snapshot["bus_enabled"] and
                all(field["quality"] == "unavailable" and field["value"] is None
                    for field in snapshot["measurements"].values()))

    inbox.wait(TELEMETRY, all_unavailable, since=since)


def publish(client: mqtt.Client, suffix: str, value: str, *, retain: bool = False) -> None:
    result = client.publish(PREFIX + "/" + suffix, value, qos=1, retain=retain)
    result.wait_for_publish(timeout=8)
    if result.rc != mqtt.MQTT_ERR_SUCCESS:
        raise AssertionError(f"MQTT publish failed for {suffix}: {result.rc}")


def fresh_sensor(value: float) -> str:
    return json.dumps({"value_c": value,
                       "observed_at": datetime.now(timezone.utc).isoformat(),
                       "source": "sensor.ci_test", "quality": "ok"})


def start_docker(name: str, *args: str) -> None:
    run("docker", "run", "-d", "--name", name, *args, timeout=45)


def exercise(image: str) -> None:
    unique = uuid.uuid4().hex[:10]
    broker_name = "vaillant-ci-broker-" + unique
    app_name = "vaillant-ci-app-" + unique
    with tempfile.TemporaryDirectory(prefix="vaillant-runtime-") as root:
        work = Path(root)
        options = work / "data"
        options.mkdir()
        adapter = TCPServer(("127.0.0.1", 0), MockEnhancedAdapter)
        adapter.connections = 0
        adapter.outbound = bytearray()
        adapter.send_telegram = threading.Event()
        adapter_thread = threading.Thread(target=adapter.serve_forever, daemon=True)
        adapter_thread.start()

        def set_options(enable_bus: bool, port: int = adapter.server_address[1]) -> None:
            (options / "options.json").write_text(json.dumps({
                "enable_bus": enable_bus, "poll_interval": 10, "room_target": 20.0,
                "network_device": f"enh:127.0.0.1:{port}",
            }), encoding="utf8")

        set_options(False)
        conf = work / "mosquitto.conf"
        conf.write_text("listener 1883 127.0.0.1\nallow_anonymous true\npersistence false\nlog_dest stdout\n", encoding="utf8")
        server, thread = start_mock_supervisor()
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                             client_id="vaillant-ci-probe-" + unique,
                             protocol=mqtt.MQTTv311)
        inbox = Inbox()

        def on_connect(mclient, _userdata, _flags, reason_code, _properties):
            if reason_code.is_failure:
                raise AssertionError("probe MQTT connection rejected")
            mclient.subscribe([(PREFIX + "/#", 1), (DISCOVERY, 1), ("ebusd/bai/FlowTemp", 1)])

        def on_message(_mclient, _userdata, message):
            inbox.add(message.topic, message.payload.decode("utf8", errors="replace"))

        client.on_connect = on_connect
        client.on_message = on_message
        client.reconnect_delay_set(min_delay=1, max_delay=3)

        def start_app(*extra: str) -> None:
            start_docker(
                app_name, "--network", "host", "-v", f"{options}:/data",
                "-e", f"SUPERVISOR_URL=http://127.0.0.1:{server.server_port}",
                "-e", "SUPERVISOR_TOKEN=ci-test-token", *extra, image,
            )

        def remove_app() -> None:
            run("docker", "rm", "-f", app_name)

        try:
            start_docker(
                broker_name, "--network", "host", "-v",
                f"{conf}:/mosquitto/config/mosquitto.conf:ro",
                "eclipse-mosquitto:2"
            )
            await_tcp(1883)
            client.connect("127.0.0.1", 1883, keepalive=10)
            client.loop_start()
            start_app()
            discovered = json.loads(inbox.wait(DISCOVERY))
            assert discovered["name"].endswith("(simulation)")
            assert discovered["availability_topic"] == PREFIX + "/availability"
            inbox.wait(PREFIX + "/availability", lambda x: x == "online")
            initial = json.loads(inbox.wait(PREFIX + "/state/runtime"))
            assert initial["controller"] == "monitor"
            assert initial["write_enabled"] is False
            assert initial["ebusd_bus_enabled"] is False
            assert initial["simulated_demand"] is False
            top = run("docker", "top", app_name).stdout
            assert "run_ebusd.py" in top and "/opt/vaillant/main.py" in top, top
            assert "/opt/vaillant/web_server.py" in top, top
            # The HTTP server runs in this disposable host-network test, but
            # refuses direct access (only actual HA Supervisor ingress may pass).
            await_tcp(8099)
            from urllib.request import urlopen
            from urllib.error import HTTPError
            try:
                urlopen("http://127.0.0.1:8099/api/v1/status", timeout=3)
                raise AssertionError("Direct non-Ingress request must be forbidden")
            except HTTPError as error:
                assert error.code == 403

            # MQTT command and timestamps -> simulation, never boiler command.
            publish(client, "control/climate/mode/set", "heat")
            publish(client, "control/climate/temperature/set", "21.5")
            publish(client, "input/room", fresh_sensor(18.2))
            publish(client, "input/outdoor", fresh_sensor(6.0))
            runtime = json.loads(inbox.wait(PREFIX + "/state/runtime",
                lambda x: json.loads(x).get("simulated_demand") is True))
            assert runtime["write_enabled"] is False
            flow = float(inbox.wait(PREFIX + "/state/heatcurve/desired_flow_c",
                                    lambda x: x != ""))
            assert 30 <= flow <= 65
            assert inbox.wait(PREFIX + "/state/climate/action", lambda x: x == "off") == "off"
            inbox.wait(PREFIX + "/state/climate/temperature", lambda x: x == "21.5")

            # An old sensor reading must not replace the valid current reading.
            publish(client, "input/room", json.dumps({
                "value_c": 5, "observed_at": "2020-01-01T00:00:00Z", "source": "sensor.ci"
            }))
            # Preserve state across app restart, reject a broker-retained command.
            run("docker", "stop", "-t", "2", app_name, timeout=20)
            publish(client, "control/climate/mode/set", "off", retain=True)
            before_restart = inbox.size()
            run("docker", "start", app_name)
            inbox.wait(PREFIX + "/availability", lambda x: x == "online", since=before_restart)
            inbox.wait(PREFIX + "/state/climate/mode", lambda x: x == "heat", since=before_restart)
            inbox.wait(PREFIX + "/state/climate/temperature", lambda x: x == "21.5", since=before_restart)
            # MQTT retained mode=off should be ignored on re-subscription.
            # Input readings are deliberately NOT persisted; following a restart
            # the controller must NOT reuse a previously valid room/outdoor sensor.
            stale = json.loads(inbox.wait(PREFIX + "/state/runtime",
                lambda x: json.loads(x).get("reason") == "sensor-missing-or-stale",
                since=before_restart))
            assert stale["simulated_demand"] is False and stale["write_enabled"] is False
            publish(client, "input/room", fresh_sensor(18.2))
            publish(client, "input/outdoor", fresh_sensor(6.0))
            assert json.loads(inbox.wait(PREFIX + "/state/runtime",
                lambda x: json.loads(x).get("simulated_demand") is True,
                since=before_restart))["write_enabled"] is False

            # Reannounce MQTT discovery when Home Assistant Core comes back.
            before_birth = inbox.size()
            result = client.publish("homeassistant/status", "online", qos=1, retain=False)
            result.wait_for_publish(timeout=8)
            inbox.wait(DISCOVERY, since=before_birth)

            # Live broker outage/restart -> app reconnects and republishes discovery.
            before_broker = inbox.size()
            run("docker", "restart", "-t", "1", broker_name, timeout=35)
            await_tcp(1883)
            renewed = json.loads(inbox.wait(DISCOVERY, since=before_broker, timeout=60))
            assert renewed["name"].endswith("(simulation)")
            inbox.wait(PREFIX + "/availability", lambda x: x == "online",
                       since=before_broker, timeout=60)

            # Fault injection: kill only the Python controller (NOT the container
            # and NOT ebusd). s6 must supervise it back into service.
            controller_command = r"""
import os, signal
needle = "/opt/vaillant/" + "main.py"
matches = []
for entry in os.scandir("/proc"):
    if not entry.name.isdecimal():
        continue
    try:
        with open(f"/proc/{entry.name}/cmdline", "rb") as stream:
            command = stream.read().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        continue
    if needle in command and "python" in command:
        matches.append(int(entry.name))
if len(matches) != 1:
    raise SystemExit(f"Expected one controller, found {matches}")
os.kill(matches[0], signal.SIGKILL)
"""
            before_crash = inbox.size()
            run("docker", "exec", app_name, "/usr/bin/python3", "-c",
                controller_command, timeout=15)
            inbox.wait(PREFIX + "/availability", lambda x: x == "online",
                       since=before_crash, timeout=40)
            # On restart stored intent is restored, but sensor readings must
            # be provided again before demand is computed (fail-closed).
            inbox.wait(PREFIX + "/state/runtime",
                lambda x: json.loads(x).get("reason") == "sensor-missing-or-stale",
                since=before_crash, timeout=40)
            assert "run_ebusd.py" in run("docker", "top", app_name).stdout

            remove_app()
            assert adapter.connections == 0, "Disabled bus contacted the configured adapter"
            print("PASS: three s6 services, Ingress-only HTTP, MQTT discovery, simulated heat, retained command rejection,")
            print("      state persistence, broker restart, controller crash recovery, zero adapter connections with bus disabled")

            set_options(True)
            before_enabled = inbox.size()
            start_app("-e", "EBUSD_SCANCONFIG=full", "-e", "EBUSD_POLLINTERVAL=10")
            wait_for_log(app_name, "signal acquired", forbidden=("invalid configpath without scanconfig",))
            info = daemon_command(app_name, "info")
            assert "TCP, enhanced, readonly" in info and "poll: 0" in info, info
            found = daemon_command(app_name, "find -p -c bai")
            assert {line.split()[1] for line in found.splitlines()} == BAI_REGISTERS, found
            assert daemon_command(app_name, "find -r -w -c bai").startswith("ERR:")
            assert daemon_command(app_name, "read -c bai FlowTemp") == "ERR: no data stored"
            assert daemon_command(app_name, "read -f -c bai FlowTemp").startswith("ERR:")
            expect_unavailable(inbox, before_enabled)
            adapter.send_telegram.set()
            inbox.wait("ebusd/bai/FlowTemp", lambda text: bool(text) and json.loads(text)["temp"]["value"] == 32)
            snapshot = json.loads(inbox.wait(TELEMETRY,
                lambda text: json.loads(text)["measurements"]["flow_actual_c"]["value"] == 32,
                since=before_enabled))
            assert snapshot["measurements"]["flow_actual_c"]["quality"] == "cache_unverified"
            remove_app()
            assert adapter.connections == 1
            assert adapter.outbound == b"\xc0\x81", f"Unexpected TX to adapter: {adapter.outbound.hex()}"
            print("PASS: compiled ebusd initialized with passive BAI decoders and MQTT, adapter received INIT only")

            bad_config = work / "bad-config"
            bad_config.mkdir()
            for expected in ("Missing or empty BAI decoder file", "ebusd rejected BAI decoder configuration"):
                since = inbox.size()
                start_app("-v", f"{bad_config}:/opt/vaillant/ebusd_config:ro")
                wait_for_log(app_name, expected, forbidden=("Starting ebusd in STRICT",))
                expect_unavailable(inbox, since)
                logs = wait_for_log(app_name, expected)
                assert logs.count(expected) == 1, logs
                remove_app()
                (bad_config / "08.bai.csv").write_text("u,bai\n", encoding="utf8")
            assert adapter.connections == 1, "Invalid decoder configuration contacted the adapter"

            missing_path = run("docker", "run", "--rm", "--network", "none",
                "--entrypoint", "/usr/local/bin/ebusd", image, "--checkconfig", "--readonly",
                "--pollinterval=0", "--configpath=/missing-decoder-directory", check=False)
            assert missing_path.returncode != 0 and "error reading config files" in (
                missing_path.stdout + missing_path.stderr)

            with socket.socket() as unavailable:
                unavailable.bind(("127.0.0.1", 0))  # Keep a TCP port reserved but closed to connections.
                set_options(True, unavailable.getsockname()[1])
                since = inbox.size()
                start_app()
                wait_for_log(app_name, "unable to open", forbidden=("signal acquired",))
                expect_unavailable(inbox, since)
                await_tcp(8888)
                assert "signal: no signal" in daemon_command(app_name, "info")
                assert daemon_command(app_name, "read -c bai FlowTemp") == "ERR: no data stored"
            print("PASS: missing decoder, invalid decoder, invalid path, refused adapter, unavailable telemetry")
        except Exception as error:
            # Print recent container output on failure before removing containers.
            # The mock broker has no real credentials; the add-on never logs its
            # Supervisor token or MQTT password.
            for name in (app_name, broker_name):
                diagnostic = run("docker", "logs", "--tail", "100", name,
                                 check=False, timeout=20)
                print(f"DIAGNOSTICS for {name}:\n{diagnostic.stdout}\n{diagnostic.stderr}",
                      flush=True)
            if os.environ.get("GITHUB_ACTIONS") == "true" and isinstance(error, AssertionError):
                # Surface the failed assertion in the check result as well as the full job log.
                message = str(error).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
                print(f"::error title=Runtime smoke test::{message}", flush=True)
            raise
        finally:
            try:
                client.disconnect()
                client.loop_stop()
            except Exception:
                pass
            for name in (app_name, broker_name):
                run("docker", "rm", "-f", name, check=False, timeout=20)
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            adapter.shutdown()
            adapter.server_close()
            adapter_thread.join(timeout=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="vaillant-ebus-control:ci")
    args = parser.parse_args()
    exercise(args.image)
