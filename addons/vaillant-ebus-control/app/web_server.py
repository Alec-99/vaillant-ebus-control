"""Read-only HA Ingress WebUI bridge.

Security boundary:
* Home Assistant authenticates Ingress and forwards from Supervisor 172.30.32.2.
* Only that peer is accepted in production; no port is published on the host.
* MQTT credentials stay server-side; only allowlisted state/BAI topics are exposed.
* No MQTT publish, shell, subprocess, scan, SetMode or eBUS write endpoint.
* Cached BAI data is explicitly NOT treated as a fresh physical measurement.
"""
from __future__ import annotations

from collections import Counter, deque
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import threading
import time
from urllib.parse import parse_qs, urlsplit

from vaillant_control.ebusd_client import ALLOWED, request as read_cached
from vaillant_control.settings import load_settings
from vaillant_control.supervisor import mqtt_broker
from vaillant_control.telemetry import NAME_BY_REGISTER, decode, utc_now, validate_snapshot, legacy_schema1
from vaillant_control.mqtt_api import MAX_PAYLOAD, parse_object, timestamp_utc, validate_runtime
from vaillant_control.raw_evidence import admin_ingress, capture_archive
from vaillant_control.passive_decoder import analyze as decode_capture

LOG = logging.getLogger("vaillant-webui")
WEB_ROOT = Path(__file__).resolve().parent / "webui"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/curve_simulator.js": ("curve_simulator.js", "text/javascript; charset=utf-8"),
    "/mqtt_viewer.js": ("mqtt_viewer.js", "text/javascript; charset=utf-8"),
    "/live_adapter.js": ("live_adapter.js", "text/javascript; charset=utf-8"),
}
INGRESS_PEERS = frozenset({"172.30.32.2"})
MAX_MESSAGES = 200
MAX_EVENTS = 80
MAX_DECODED_DOWNLOAD_BYTES = 16 * 1024 * 1024
PREFIX = "vaillant_ebus/v1/"
STATE_SUFFIXES = frozenset({
    "availability", "state/runtime", "state/boiler/telemetry", "state/boiler/telemetry_v2",
    "state/boiler/diagnostics", "state/climate/temperature",
    "state/climate/mode", "state/climate/current_temperature",
    "state/climate/action", "state/weather/outdoor",
    "state/heatcurve/desired_flow_c",
})


def allowed_topic(path: str) -> bool:
    if not isinstance(path, str):
        return False
    if path.startswith(PREFIX):
        return path[len(PREFIX):] in STATE_SUFFIXES
    if path.startswith("ebusd/bai/"):
        return path[len("ebusd/bai/"):] in ALLOWED
    return False


class ReadOnlyState:
    def __init__(self, bus_enabled: bool = False, *, clock=utc_now, poll_interval=30, raw_capture=False):
        self.clock = clock
        self.max_age = timedelta(seconds=2 * poll_interval)
        self.received = {}
        self.last_observations = {}
        self.produced = {}
        self.rejections = Counter()
        self.last_clock = None
        self.session_start = None
        self.bus_enabled = bus_enabled
        self.raw_capture = raw_capture is True and bus_enabled is True
        self.connected = False
        self.condition = threading.Condition()
        self.messages = deque(maxlen=MAX_MESSAGES)
        self.events = deque(maxlen=MAX_EVENTS)
        self.sequence = 0
        self.runtime = None
        self.telemetry = None
        self.availability = "unknown"
        self.last_message_at = None

    def set_connected(self, connected: bool):
        with self.condition:
            self.connected = bool(connected)
            if not connected:
                self._clear()
                self.availability = "unknown"
            self.condition.notify_all()

    def _clear(self):
        self.runtime = self.telemetry = None
        self.session_start = self.clock()

    def _expire(self, now):
        if self.last_clock and now < self.last_clock:
            self._clear()
        self.last_clock = now
        for key in ("runtime", "telemetry"):
            if getattr(self, key) and now - self.produced[key] > self.max_age:
                setattr(self, key, None)
                if key == "runtime":
                    self.telemetry = None

    def _accept(self, key, payload, retained, now):
        if retained or not self.connected or self.availability != "online":
            self.rejections["retained" if retained else "not-online"] += 1
            return
        try:
            data = parse_object(payload)
            stamp = timestamp_utc(data.get("timestamp" if key == "runtime" else "sampled_at"))
            if key in self.produced and stamp <= self.produced[key]:
                self.rejections[key + "-replay"] += 1
                return
            if (not timedelta(0) <= now - stamp <= self.max_age
                    or self.session_start and stamp < self.session_start):
                self.rejections[key + "-time"] += 1
                return
            if key == "runtime":
                validate_runtime(data, self.bus_enabled)
                self.last_observations = data["sensors"]
            else:
                validate_snapshot(data, self.bus_enabled)
                if timestamp_utc(data["completed_at"]) > now:
                    raise ValueError("future")
        except ValueError:
            self.rejections[key + "-invalid"] += 1
            setattr(self, key, None)
            if key == "runtime":
                self.telemetry = None
            return
        self.received[key] = now
        self.produced[key] = stamp
        setattr(self, key, data)

    def ingest(self, path: str, payload: bytes, qos: int = 0, retained: bool = False):
        if not allowed_topic(path) or not isinstance(payload, bytes) or type(qos) is not int or qos not in (0, 1, 2):
            return False
        # Never decode or store arbitrary household MQTT payloads.
        text = payload[:MAX_PAYLOAD].decode("utf-8", errors="replace")
        with self.condition:
            now = self.clock()
            self._expire(now)
            stamp = now.isoformat()
            self.sequence += 1
            self.messages.append({
                "id": self.sequence, "topic": path, "payload": text,
                "qos": int(qos), "retained": bool(retained), "timestamp": stamp,
                "truncated": len(payload) > MAX_PAYLOAD,
            })
            self.last_message_at = stamp
            suffix = path[len(PREFIX):] if path.startswith(PREFIX) else ""
            if suffix == "availability":
                self.received["availability"] = now
                self.availability = text if payload in (b"online", b"offline") else "unknown"
                if self.availability != "online":
                    self._clear()
            elif suffix == "state/runtime":
                self._accept("runtime", payload, retained, now)
            elif suffix == "state/boiler/telemetry_v2":
                self._accept("telemetry", payload, retained, now)
            self.events.append({
                "id": self.sequence, "timestamp": stamp,
                "type": "mqtt-received", "topic": path,
                "description": "Read-only status ontvangen",
            })
            self.condition.notify_all()
        return True

    def snapshot(self, after: int = 0) -> dict:
        with self.condition:
            return {
                "connected": self.connected,
                "source": "mqtt-read-only",
                "last_received_at": self.last_message_at,
                "latest_id": self.sequence,
                "messages": [dict(msg) for msg in self.messages if msg["id"] > after],
            }

    def status(self) -> dict:
        with self.condition:
            now = self.clock()
            self._expire(now)
            ready = self.connected and self.availability == "online" and self.runtime is not None
            batch = self.telemetry if ready and self.bus_enabled else None
            sensors = {}
            runtime = self.runtime if ready else None
            # Keep only timing metadata visible during silence, never an old decision.
            for role, item in self.last_observations.items():
                latest = dict(item)
                if not ready:
                    latest["reason"] = "history"
                if item["observed_at"]:
                    latest["age_s"] = (now - timestamp_utc(item["observed_at"])).total_seconds()
                    if item["reason"] == "ok" and now > timestamp_utc(item["expires_at"]):
                        latest["reason"] = "expired"
                        runtime = None
                sensors[role] = latest
            cache = "unknown" if self.bus_enabled else "disabled"
            count = 0
            if batch:
                count = sum(x["quality"] == "cache_unverified" for x in batch["measurements"].values())
                cache = "complete" if count == len(NAME_BY_REGISTER) else "partial" if count else "unavailable"
            return {
                "status_at": now.isoformat(), "max_age_s": self.max_age.total_seconds(),
                "producer_ready": ready, "cache_result": cache, "cache_value_count": count,
                "decoder_ready": None,  # no launcher or decoder readiness signal
                "sensor_status": sensors,
                "last_evaluated_at": self.produced["runtime"].isoformat() if "runtime" in self.produced else None,
                "received_age_s": {k: (now - v).total_seconds() for k, v in self.received.items() if v <= now},
                "produced_age_s": {k: (now - v).total_seconds() for k, v in self.produced.items() if v <= now},
                "rejections": dict(self.rejections),
                "mode": "monitor-only", "write_enabled": False,
                "mqtt_connected": self.connected,
                "boiler_bus_enabled": self.bus_enabled,
                "raw_capture_opt_in": self.raw_capture,
                "boiler_measurement_freshness_verified": False,
                "controller_availability": self.availability,
                "last_received_at": self.last_message_at,
                "runtime": runtime,
                "telemetry": legacy_schema1(batch) if batch else None,
                "telemetry_v2": batch,
            }

    def recent_events(self) -> dict:
        with self.condition:
            return {"events": list(self.events), "source": "mqtt-read-only"}


def terminal_command(command: str, state: ReadOnlyState, reader=read_cached) -> dict:
    """Exact allowlist. The only wire-facing command reads the passive ebusd cache."""
    if not isinstance(command, str) or len(command) > 80:
        raise ValueError("Ongeldig commando")
    cmd = command.strip()
    if cmd == "help":
        return {
            "command": cmd, "kind": "help",
            "output": "Toegestaan: help, info, state, read -c bai REGISTER. Alleen vooraf toegestane BAI-cacheregisters. Geen shell, writes, scans of -f.",
        }
    if cmd == "info":
        snap = state.status()
        return {
            "command": cmd, "kind": "status",
            "output": "WebUI bridge: monitor-only; MQTT: " +
                      ("verbonden" if snap["mqtt_connected"] else "niet verbonden") +
                      "; eBUS-cache: " + ("ingeschakeld" if state.bus_enabled else "uitgeschakeld") +
                      ". Geen brander- of pompcommando's.",
        }
    if cmd == "state":
        snap = state.status()
        return {
            "command": cmd, "kind": "status",
            "output": "Producent meldt " + snap["controller_availability"] +
                      (" · recente runtime" if snap["producer_ready"] else " · geen actuele runtime") +
                      " · werkelijke ketelactie en meettijd onbekend.",
        }
    parts = cmd.split(" ")
    if len(parts) != 4 or parts[:3] != ["read", "-c", "bai"] or parts[3] not in ALLOWED:
        raise ValueError("Commando geweigerd: uitsluitend read -c bai [toegestaan register]")
    if not state.bus_enabled:
        return {"command": cmd, "kind": "unavailable",
                "output": "eBUS uitgeschakeld. Geen cache-uitlezing uitgevoerd."}
    field = NAME_BY_REGISTER[parts[3]]
    read_at = state.clock().isoformat()
    try:
        raw = reader(parts[3])
        value = decode(field, raw)
    except (OSError, ValueError, TypeError, UnicodeError, TimeoutError):
        return {"command": cmd, "kind": "unavailable",
                "output": "Geen geldige cachewaarde beschikbaar; geen eBUS-telegram verstuurd."}
    return {
        "command": cmd, "kind": "cache_unverified", "read_at": read_at, "observed_at": None,
        "output": str(value) + (" " + field.unit if field.unit else "") +
                  (" (aanvoer of retour onbekend)" if field.register == "FlowTempDesired" else "") +
                  " (ebusd-cache " + read_at + ", fysieke meettijd onbekend, geen live waarde)",
        "value": value, "unit": field.unit, "freshness_verified": False,
    }


class IngressHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state: ReadOnlyState
    trusted_peers = INGRESS_PEERS
    root = WEB_ROOT
    terminal_reader = staticmethod(read_cached)
    active_streams = threading.BoundedSemaphore(4)
    active_exports = threading.BoundedSemaphore(1)

    def log_message(self, fmt, *args):
        LOG.debug("%s %s", self.client_address[0], fmt % args)

    def _headers(self, status, kind, size=None, attachment=False, decoded_attachment=False):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; connect-src 'self'; script-src 'self'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         "object-src 'none'; base-uri 'self'; form-action 'none'")
        if size is not None:
            self.send_header("Content-Length", str(size))
        if attachment:
            self.send_header("Content-Disposition", 'attachment; filename="vaillant-ebus-raw-preview.zip"')
        elif decoded_attachment:
            self.send_header("Content-Disposition", 'attachment; filename="vaillant-ebus-decoded-preview.json"')
        self.end_headers()

    def _json(self, value, status=200):
        body = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def do_POST(self):
        if self.client_address[0] not in self.trusted_peers:
            self._json({"error": "Ingress-only access"}, 403)
        else:
            self._json({"error": "Read-only; POST not supported"}, 405)

    def do_GET(self):
        if self.client_address[0] not in self.trusted_peers:
            return self._json({"error": "Ingress-only access"}, 403)
        parsed = urlsplit(self.path)
        path = parsed.path
        if path in ("/api/v1/raw-capture/download", "/api/v1/raw-capture/decoded",
                    "/api/v1/raw-capture/decoded-preview"):
            if self.path != path:
                return self._json({"error": "Not found"}, 404)
            return self._raw_download(decoded=path != "/api/v1/raw-capture/download",
                                      preview=path == "/api/v1/raw-capture/decoded-preview")
        if path in STATIC:
            name, mime = STATIC[path]
            body = (self.root / name).read_bytes()
            self._headers(200, mime, len(body))
            self.wfile.write(body)
            return
        if path == "/api/v1/status":
            return self._json(self.state.status())
        if path == "/api/v1/diagnostics":
            return self._json({
                "source": "ebusd-cache", "freshness_verified": False,
                "telemetry": self.state.status()["telemetry"],
            })
        if path == "/api/v1/events":
            return self._json(self.state.recent_events())
        if path == "/api/v1/mqtt":
            value = parse_qs(parsed.query).get("after", ["0"])[0]
            if not value.isdecimal() or len(value) > 15:
                return self._json({"error": "Invalid after index"}, 400)
            return self._json(self.state.snapshot(int(value)))
        if path == "/api/v1/terminal":
            values = parse_qs(parsed.query).get("command", [])
            if len(values) != 1:
                return self._json({"error": "One read-only command required"}, 400)
            try:
                return self._json(terminal_command(values[0], self.state, self.terminal_reader))
            except ValueError:
                return self._json({"error": "Command not allowed"}, 400)
        if path == "/api/v1/mqtt/stream":
            value = parse_qs(parsed.query).get("after", ["0"])[0]
            if not value.isdecimal() or len(value) > 15:
                return self._json({"error": "Invalid after index"}, 400)
            header_index = self.headers.get("Last-Event-ID", "")
            if header_index.isdecimal() and len(header_index) <= 15:
                value = str(max(int(value), int(header_index)))
            return self._stream(int(value))
        return self._json({"error": "Not found"}, 404)

    def _raw_download(self, *, decoded=False, preview=False):
        if not admin_ingress(self.client_address[0], self.headers):
            return self._json({"error": "Administrator Ingress required"}, 403)
        if self.state.raw_capture is not True:
            return self._json({"error": "Raw capture not enabled"}, 404)
        if not self.active_exports.acquire(blocking=False):
            return self._json({"error": "Download already in progress"}, 429)
        try:
            try:
                body = capture_archive(enabled=True, authorized=True, snapshot_at=self.state.clock())
                if decoded:
                    summary, records = decode_capture(body, collect_records=True)
                    if preview:
                        # Current file only; no chronology across rotations is inferred.
                        sample = {}
                        for row in records:
                            if row["source_native_file"] == "ebus-raw.log":
                                sample[row["family"]] = row
                        result = {"summary": summary, "sample_current_file": list(sample.values())}
                    else:
                        result = {"summary": summary, "records": records}
                    body = json.dumps(result, ensure_ascii=False, allow_nan=False,
                                      separators=(",", ":")).encode("utf-8")
                    if len(body) > MAX_DECODED_DOWNLOAD_BYTES:
                        raise ValueError("decoded export bound exceeded")
            except (OSError, ValueError, PermissionError):
                return self._json({"error": "No stable bounded passive decode available; capture or decoder refused"
                                   if decoded else "No stable bounded native log available; retry after a short capture"}, 409)
            self.connection.settimeout(15)
            self.close_connection = True
            self._headers(200, "application/json; charset=utf-8" if decoded else "application/zip",
                          len(body), attachment=not decoded, decoded_attachment=decoded and not preview)
            self.wfile.write(body)
        except (ConnectionError, TimeoutError, OSError):
            self.close_connection = True
        finally:
            self.active_exports.release()

    def _stream(self, since):
        if not self.active_streams.acquire(blocking=False):
            return self._json({"error": "Too many streams"}, 429)
        try:
            self._headers(200, "text/event-stream; charset=utf-8")
            self.wfile.write(b": read-only MQTT notifications\n\n")
            self.wfile.flush()
            until = time.monotonic() + 25
            while time.monotonic() < until:
                snap = self.state.snapshot(since)
                for msg in snap["messages"]:
                    data = json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
                    self.wfile.write(("id: " + str(msg["id"]) + "\ndata: " + data + "\n\n").encode("utf-8"))
                    since = msg["id"]
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
                with self.state.condition:
                    self.state.condition.wait(timeout=2)
        except (ConnectionError, BrokenPipeError, TimeoutError, OSError):
            pass
        finally:
            self.close_connection = True
            self.active_streams.release()


def make_server(state: ReadOnlyState, address=("0.0.0.0", 8099),
                trusted_peers=INGRESS_PEERS, root=WEB_ROOT,
                reader=read_cached):
    """Test injection of trusted peers is NOT used in production startup."""
    handler = type("ReadOnlyIngress", (IngressHandler,), {
        "state": state, "trusted_peers": frozenset(trusted_peers),
        "root": Path(root), "terminal_reader": staticmethod(reader),
        "active_streams": threading.BoundedSemaphore(4),
        "active_exports": threading.BoundedSemaphore(1),
    })
    return ThreadingHTTPServer(address, handler)


def attach_mqtt(state: ReadOnlyState, stop: threading.Event):
    """MQTT observer is separate from the monitor controller; never publishes."""
    import paho.mqtt.client as mqtt
    while not stop.is_set():
        client = None
        try:
            broker = mqtt_broker()
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                 client_id="vaillant-webui-readonly", protocol=mqtt.MQTTv311)
            if broker.username:
                client.username_pw_set(broker.username, broker.password)
            if broker.ssl:
                client.tls_set()
            client.reconnect_delay_set(min_delay=1, max_delay=30)

            def on_connect(cli, userdata, flags, reason, properties):
                ok = not reason.is_failure
                state.set_connected(ok)
                if ok:
                    # No climate command / raw publish / arbitrary household topics.
                    for name in ("vaillant_ebus/v1/state/#",
                                 "vaillant_ebus/v1/availability", "ebusd/bai/+"):
                        cli.subscribe(name, qos=0)

            def on_disconnect(cli, userdata, flags, reason, properties):
                state.set_connected(False)

            def on_message(cli, userdata, msg):
                state.ingest(msg.topic, msg.payload, msg.qos, msg.retain)

            client.on_connect = on_connect
            client.on_disconnect = on_disconnect
            client.on_message = on_message
            client.connect_async(broker.host, broker.port, keepalive=45)
            client.loop_start()
            # Paho owns automatic reconnect after broker or network failure.
            while not stop.wait(2):
                pass
        except (OSError, ValueError, RuntimeError) as exc:
            LOG.warning("MQTT viewer disconnected: %s", type(exc).__name__)
            stop.wait(10)
        finally:
            state.set_connected(False)
            if client:
                try:
                    client.disconnect()
                    client.loop_stop()
                except (OSError, RuntimeError):
                    pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = load_settings()
    state = ReadOnlyState(bus_enabled=settings.enable_bus, poll_interval=settings.poll_interval,
                          raw_capture=settings.raw_capture)
    stop = threading.Event()
    thread = threading.Thread(target=attach_mqtt, args=(state, stop), daemon=True)
    thread.start()
    # Production access ALWAYS restricted to HA Supervisor ingress proxy.
    with make_server(state) as server:
        LOG.warning("WebUI Ingress monitor-only on 8099; no eBUS or shell writes")
        try:
            server.serve_forever(poll_interval=0.4)
        finally:
            stop.set()
            thread.join(timeout=3)


if __name__ == "__main__":
    main()
