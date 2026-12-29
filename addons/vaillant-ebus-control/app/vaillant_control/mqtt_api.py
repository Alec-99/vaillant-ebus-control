"""Versioned MQTT climate contract, input validators and discovery payloads."""
from __future__ import annotations
import json
import re
from datetime import datetime, timezone
from math import isfinite
from .algorithm import Reading, MAX_AGE, FUTURE_TOLERANCE, MAX_PAIR_SKEW

PREFIX = "vaillant_ebus/v1"


def topic(suffix: str) -> str:
    return f"{PREFIX}/{suffix}"


MAX_PAYLOAD = 8192
ROLES = ("room", "outdoor")


def bounded_text(payload: bytes | str) -> str:
    if not isinstance(payload, (str, bytes)) or len(payload) > MAX_PAYLOAD:
        raise ValueError("size")
    if isinstance(payload, bytes):
        return payload.decode("utf-8")
    if len(payload.encode("utf-8")) > MAX_PAYLOAD:
        raise ValueError("size")
    return payload


def parse_object(payload: bytes | str, *, sensor=False) -> dict:
    """Bound even rejected input. No duplicate keys, arrays or non-JSON numbers."""
    def object_pairs(pairs):
        obj = dict(pairs)
        if len(pairs) != len(obj) or len(obj) > 32:
            raise ValueError("keys")
        return obj

    def check(value, depth):
        if depth > 6 or isinstance(value, list):
            raise ValueError("structure")
        if isinstance(value, dict):
            for key, child in value.items():
                key.encode("utf-8")
                check(child, depth + 1)
        elif isinstance(value, str):
            value.encode("utf-8")
        elif type(value) in (float, int) and not isfinite(value):
            raise ValueError("number")

    try:
        msg = json.loads(bounded_text(payload), object_pairs_hook=object_pairs)
        if not isinstance(msg, dict):
            raise ValueError("object")
        # A nonfinite value cannot be a reading. Preserve the identity of an
        # otherwise well-formed fault so a newer one can invalidate the role.
        if sensor and type(msg.get("value_c")) in (float, int):
            try:
                finite = isfinite(msg["value_c"])
            except OverflowError:
                finite = False
            if not finite:
                msg["value_c"] = None
        check(msg, 0)
        return msg
    except (ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("invalid-json") from exc


def timestamp_utc(stamp: str) -> datetime:
    if not isinstance(stamp, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])", stamp):
        raise ValueError("timestamp")
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError("timestamp") from exc


def sensor_identity(msg: dict) -> tuple[str, datetime]:
    source = msg.get("source")
    if (not isinstance(source, str) or not 1 <= len(source) <= 128
            or source != source.strip() or not source.isprintable()):
        raise ValueError("source")
    return source, timestamp_utc(msg.get("observed_at"))


def sensor_value(msg: dict, kind: str) -> float:
    if kind not in ROLES or msg.keys() - {"value_c", "observed_at", "source", "quality", "unit"}:
        raise ValueError("schema")
    if msg.get("quality") != "ok":
        raise ValueError("quality" if "quality" in msg else "missing-quality")
    if msg.get("unit", "°C") not in ("°C", "C"):
        raise ValueError("unit")
    value = msg.get("value_c")
    low = -20 if kind == "room" else -50
    if type(value) not in (int, float) or not low <= value <= 60:
        raise ValueError("value")
    return float(value)


def parse_room_or_outdoor(payload: str | bytes, kind: str) -> Reading:
    msg = parse_object(payload)
    source, observed = sensor_identity(msg)
    return Reading(sensor_value(msg, kind), observed, source)


def parse_setpoint(payload: str | bytes) -> float:
    try:
        value = float(bounded_text(payload))
    except (TypeError, ValueError) as exc:
        raise ValueError("Temperature setpoint must be numeric") from exc
    if not isfinite(value) or not 5 <= value <= 30:
        raise ValueError("Temperature setpoint must be 5..30°C")
    return round(value, 1)


def parse_mode(payload: str | bytes) -> str:
    payload = bounded_text(payload)
    if payload not in ("heat", "off"):
        raise ValueError("Mode must be heat or off")
    return payload


def discovery(prefix: str = PREFIX) -> dict:
    return {
        "name": "Vaillant Virtual Thermostat (simulation)",
        "unique_id": "vaillant_ebus_virtual_climate",
        "device": {"identifiers": ["vaillant_ebus_virtual"], "name": "Vaillant eBUS Controller", "manufacturer": "Community", "model": "Monitor-only prototype"},
        "modes": ["off", "heat"],
        "min_temp": 5, "max_temp": 30, "temp_step": 0.5, "temperature_unit": "C",
        "optimistic": False,
        "mode_command_topic": f"{prefix}/control/climate/mode/set",
        "mode_state_topic": f"{prefix}/state/climate/mode",
        "temperature_command_topic": f"{prefix}/control/climate/temperature/set",
        "temperature_state_topic": f"{prefix}/state/climate/temperature",
        "current_temperature_topic": f"{prefix}/state/climate/current_temperature",
        "action_topic": f"{prefix}/state/climate/action",
        "availability_topic": f"{prefix}/availability",
        "payload_available": "online", "payload_not_available": "offline",
    }


def require(valid):
    if not valid:
        raise ValueError("schema")


def validate_runtime(data: dict, bus_enabled: bool) -> datetime:
    """Check the monitor contract before exposing a broker object to Ingress."""
    require(data.keys() == {"controller", "write_enabled", "ebusd_bus_enabled", "pump_control",
                            "simulated_demand", "simulated_flow_c", "reason", "timestamp",
                            "sensors", "rejections"})
    require(data["controller"] == "monitor" and data["write_enabled"] is False
            and data["ebusd_bus_enabled"] is bus_enabled and data["pump_control"] == "native-only")
    stamp = timestamp_utc(data["timestamp"])
    counts = data["rejections"]
    require(isinstance(counts, dict) and all(
        re.fullmatch(r"(room|outdoor|other)-[a-z-]{1,24}", key) and type(n) is int and n >= 0
        for key, n in counts.items()))
    sensors = data["sensors"]
    require(isinstance(sensors, dict) and set(sensors) == set(ROLES))
    good = []
    for item in sensors.values():
        require(isinstance(item, dict) and item.keys() == {"reason", "age_s", "observed_at", "expires_at"})
        if item["reason"] == "missing":
            require(item["observed_at"] is item["expires_at"] is item["age_s"] is None)
            continue
        observed = timestamp_utc(item["observed_at"])
        require(timestamp_utc(item["expires_at"]) - observed == MAX_AGE
                and type(item["age_s"]) in (int, float)
                and item["age_s"] == (stamp - observed).total_seconds())
        if item["reason"] == "ok":
            require(-FUTURE_TOLERANCE <= stamp - observed <= MAX_AGE)
            good.append(observed)
        else:
            require(item["reason"] in ("expired", "clock-rollback", "quality", "missing-quality",
                                       "value", "unit", "schema"))
    demand, flow = data["simulated_demand"], data["simulated_flow_c"]
    require(type(demand) is bool)
    coherent = len(good) == 2 and abs(good[0] - good[1]) <= MAX_PAIR_SKEW
    if demand:
        require(type(flow) in (float, int) and 20 <= flow <= 85
                and data["reason"] == "simulated-heat-request" and coherent)
    else:
        expected = ("sensor-missing-or-stale" if len(good) < 2 else
                    "target-satisfied" if coherent else "sensor-pair-skew")
        require(flow is None and data["reason"] in ("mode-off", expected))
    return stamp
