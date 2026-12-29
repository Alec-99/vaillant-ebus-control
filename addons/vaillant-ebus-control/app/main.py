"""MQTT-first, **simulation-only** Vaillant thermostat service.

No code path in this file emits eBUS SetMode or changes the physical pump.
"""
from __future__ import annotations
from collections import Counter
from datetime import datetime
import json
import logging
from pathlib import Path
import threading
import time

from vaillant_control.algorithm import Curve, Thermostat, Reading, MAX_AGE, FUTURE_TOLERANCE
from vaillant_control.settings import load_settings
from vaillant_control.mqtt_api import (topic, parse_setpoint, parse_mode, discovery,
                                       parse_object, sensor_identity, sensor_value, ROLES)
from vaillant_control.storage import load as load_intent, save as save_intent
from vaillant_control.supervisor import mqtt_broker
from vaillant_control.ebusd_client import request as read_diagnostic
from vaillant_control.telemetry import capture, legacy_values, legacy_schema1, utc_now

LOG = logging.getLogger("vaillant-control")


class ControllerService:
    def __init__(self, settings, storage: Path, *, clock=utc_now):
        self.settings = settings
        self.storage = storage
        self.mode, self.target = load_intent(storage, settings.room_target)
        self.room = None
        self.outdoor = None
        self.clock = clock
        self.last_clock = None
        self.sources = {}
        self.observed = {}
        self.reasons = dict.fromkeys(ROLES, "missing")
        self.rejections = Counter()
        self.lock = threading.Lock()
        self.thermostat = Thermostat(Curve(slope=settings.curve_slope, kp=settings.room_kp,
                                           ki=settings.room_ki, min_flow=settings.flow_min,
                                           max_flow=settings.flow_max))
        self.mqtt = None
        self.last_batch_start = None

    def _expire(self, now: datetime) -> bool:
        rollback = self.last_clock is not None and now < self.last_clock
        self.last_clock = now
        changed = False
        for role in ROLES:
            reading = getattr(self, role)
            if reading and (rollback or not reading.valid(now)):
                self._invalidate(role, "clock-rollback" if rollback else "expired", now)
                changed = True
        return changed

    def _invalidate(self, role, reason, now):
        setattr(self, role, None)
        self.reasons[role] = reason
        self.thermostat.reset(now)

    def _sensor(self, role, payload, now):
        msg = parse_object(payload, sensor=True)
        source, observed = sensor_identity(msg)
        if role in self.sources and self.sources[role] != source:
            raise ValueError("source-change")
        if role in self.observed and observed <= self.observed[role]:
            raise ValueError("replay")
        if not -FUTURE_TOLERANCE <= now - observed <= MAX_AGE:
            raise ValueError("age")
        try:
            value = sensor_value(msg, role)
        except ValueError as exc:
            if role not in self.sources:
                raise
            # A newer, attributable bad observation advances the watermark too.
            self.rejections[role + "-" + str(exc)] += 1
            self._invalidate(role, str(exc), now)
        else:
            self.sources[role] = source
            setattr(self, role, Reading(value, observed, source))
            self.reasons[role] = "ok"
        self.observed[role] = observed

    def handle(self, path: str, payload: str | bytes, *, retained: bool = False) -> bool:
        """True means publish a change, including an attributable fault or expiry."""
        with self.lock:
            now = self.clock()
            changed = self._expire(now)
            role = next((r for r in ROLES if path == topic("input/" + r)), None)
            try:
                if retained:
                    raise ValueError("retained")
                if role:
                    self._sensor(role, payload, now)
                elif path == topic("control/climate/temperature/set"):
                    self.target = parse_setpoint(payload)
                    save_intent(self.storage, self.mode, self.target)
                elif path == topic("control/climate/mode/set"):
                    self.mode = parse_mode(payload)
                    save_intent(self.storage, self.mode, self.target)
                else:
                    raise ValueError("topic")
                return True
            except (ValueError, OSError) as exc:
                code = str(exc) if str(exc) in (
                    "invalid-json", "source", "timestamp", "source-change", "age", "replay",
                    "quality", "missing-quality", "unit", "schema", "value", "retained", "topic"
                ) else "invalid"
                self.rejections[(role or "other") + "-" + code] += 1
                return changed

    def _sensor_status(self, role, now):
        stamp = self.observed.get(role)
        return {"reason": self.reasons[role],
                "observed_at": stamp.isoformat() if stamp else None,
                "age_s": (now - stamp).total_seconds() if stamp else None,
                "expires_at": (stamp + MAX_AGE).isoformat() if stamp else None}

    def publish_snapshot(self, *, expiry_only=False):
        with self.lock:
            now = self.clock()
            expired = self._expire(now)
            if expiry_only and not expired:
                return
            decision = self.thermostat.evaluate(mode=self.mode, target=self.target,
                                                room=self.room, outdoor=self.outdoor, now=now)
            states = {"climate/temperature": str(self.target), "climate/mode": self.mode,
                      # Actual boiler HVAC action is unknown; don't advertise simulation as real heat.
                      "climate/action": "off", "heatcurve/desired_flow_c": "" if decision.requested_flow_c is None else str(decision.requested_flow_c),
                      "runtime": json.dumps({"controller": "monitor", "write_enabled": False,
                                             "ebusd_bus_enabled": self.settings.enable_bus,
                                             "simulated_demand": decision.demand,
                                             "reason": decision.reason,
                                             "simulated_flow_c": decision.requested_flow_c,
                                             "sensors": {r: self._sensor_status(r, now) for r in ROLES},
                                             "rejections": dict(self.rejections),
                                             "pump_control": "native-only", "timestamp": now.isoformat()},
                                            allow_nan=False)}
            # Clearing retained temperature states prevents stale sensor data
            # from remaining an apparently valid Home Assistant measurement.
            states["climate/current_temperature"] = (
                str(self.room.value_c) if self.room is not None and self.room.valid(now) else ""
            )
            states["weather/outdoor"] = (
                str(self.outdoor.value_c) if self.outdoor is not None and self.outdoor.valid(now) else ""
            )
            for key, val in states.items():
                self.mqtt.publish(topic("state/" + key), val, qos=1, retain=True)
        if expiry_only:
            return
        # Batch 2: publish a complete typed snapshot, including explicit
        # unavailable/disabled entries. The observation time of the underlying
        # eBUS telegram is UNKNOWN; a successful cached read is not "live".
        # Never call the TCP diagnostic reader when enable_bus=false.
        telemetry = capture(bus_enabled=self.settings.enable_bus, reader=read_diagnostic, clock=self.clock)
        with self.lock:
            # Slow older batches must not overwrite newer retained diagnostics.
            start = datetime.fromisoformat(telemetry["sampled_at"])
            if self.last_batch_start is not None and start <= self.last_batch_start:
                self.rejections["other-batch-replay"] += 1
                return
            self.last_batch_start = start
            # Keep the original retained schema-1 topic, with the old flow target
            # explicitly unavailable. Only the distinct schema-2 topic reports
            # the unknown-reference boiler target value.
            self.mqtt.publish(topic("state/boiler/telemetry"),
                              json.dumps(legacy_schema1(telemetry), allow_nan=False), qos=1, retain=True)
            self.mqtt.publish(topic("state/boiler/telemetry_v2"),
                              json.dumps(telemetry, allow_nan=False), qos=1, retain=True)
            self.mqtt.publish(topic("state/boiler/diagnostics"),
                              json.dumps(legacy_values(telemetry), allow_nan=False), qos=0, retain=False)


def main():
    import paho.mqtt.client as mqtt
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = load_settings()
    service = ControllerService(settings, Path("/data/intent.json"))
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="vaillant-ebus-control", protocol=mqtt.MQTTv311)
    service.mqtt = client
    broker = mqtt_broker()
    if broker.username:
        client.username_pw_set(broker.username, broker.password)
    if broker.ssl:
        client.tls_set()
    client.will_set(topic("availability"), "offline", qos=1, retain=True)
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.max_queued_messages_set(100)

    def announce_discovery(client):
        client.publish("homeassistant/climate/vaillant_ebus_virtual/config",
                       json.dumps(discovery()), qos=1, retain=True)

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            LOG.error("MQTT connection denied: %s", reason_code)
            return
        for suffix in ("control/climate/temperature/set", "control/climate/mode/set", "input/room", "input/outdoor"):
            client.subscribe(topic(suffix), qos=1)
        client.subscribe("homeassistant/status", qos=1)
        # Discovery and current accepted state are republished on reconnect.
        announce_discovery(client)
        client.publish(topic("availability"), "online", qos=1, retain=True)
        service.publish_snapshot()

    def on_message(client, userdata, msg):
        if msg.topic == "homeassistant/status":
            if msg.payload == b"online":
                announce_discovery(client)
            return
        if service.handle(msg.topic, msg.payload, retained=msg.retain):
            service.publish_snapshot()

    def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
        LOG.warning("MQTT disconnected: %s", reason_code)

    client.on_connect = on_connect
    client.on_message = on_message
    client.on_disconnect = on_disconnect
    client.connect_async(broker.host, broker.port, keepalive=60)
    client.loop_start()
    LOG.warning("MONITOR-ONLY controller running: no boiler writes implemented")
    try:
        next_poll = time.monotonic() + settings.poll_interval
        while True:
            time.sleep(1)
            if time.monotonic() >= next_poll:
                service.publish_snapshot()
                next_poll = time.monotonic() + settings.poll_interval
            else:
                # Expiry clears retained scalars without triggering extra cache reads.
                service.publish_snapshot(expiry_only=True)
    finally:
        client.publish(topic("availability"), "offline", qos=1, retain=True).wait_for_publish(timeout=2)
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()
