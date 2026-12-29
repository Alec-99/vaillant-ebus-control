"""Typed, read-only BAI diagnostics.

A successful ebusd cached read does NOT prove that the telegram is recent:
the reader never sends "-f", and strict --readonly may not have received
any passive update. Cache values are deliberately NOT called fresh or live.
No eBUS write/actuation interface is provided.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
import re
from typing import Callable

from .ebusd_client import SENSOR_STATUS, TEMPERATURE, parse_reply
from .mqtt_api import require, timestamp_utc

# Register names are a strict allowlist implemented in ebusd_client.
# The return mirror (second semicolon field) is NOT a temperature.
@dataclass(frozen=True)
class Field:
    name: str
    register: str
    kind: str
    unit: str | None = None
    minimum: float | None = None
    maximum: float | None = None


FIELDS = (
    Field("flow_actual_c", "FlowTemp", "number", "°C", 0, 100),
    Field("return_actual_c", "ReturnTemp", "number", "°C", 0, 100),
    Field("boiler_target_c", "FlowTempDesired", "number", "°C", 0, 100),
    Field("flame", "Flame", "switch"),
    Field("pump", "WP", "switch"),
    Field("boiler_state", "Statenumber", "integer", None, 0, 255),
    Field("modulation_desired_pct", "ModulationDesired", "number", "%", 0, 100),
    Field("remaining_boiler_block_min", "RemainingBoilerblocktime", "number", "min", 0, 300),
)
NAME_BY_REGISTER = {field.register: field for field in FIELDS}
NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
INTEGER = re.compile(r"^\d{1,3}$")


def decode(field: Field, raw: str) -> int | float | str:
    """Check the complete register layout before interpreting the first field."""
    first, reason, _ = parse_reply(field.register, raw)
    if first is None:
        raise ValueError(reason)
    return _decode_value(field, first)


def _decode_value(field: Field, first: str) -> int | float | str:
    if field.kind == "switch":
        # Do not turn unknown alarm/status texts into False.
        normalized = first.casefold()
        if normalized in ("on", "yes", "1", "true"):
            return "on"
        if normalized in ("off", "no", "0", "false"):
            return "off"
        raise ValueError("Unknown binary state")
    if field.kind == "integer":
        if not INTEGER.fullmatch(first):
            raise ValueError("Invalid integer state")
        value = int(first)
    else:
        if not NUMBER.fullmatch(first):
            raise ValueError("Invalid numeric reading")
        value = float(first)
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("Nonfinite reading")
    if field.minimum is not None and value < field.minimum:
        raise ValueError("Below validated range")
    if field.maximum is not None and value > field.maximum:
        raise ValueError("Above validated range")
    return value


# Only numeric fields and profile tokens are retained as evidence. Never echo
# arbitrary daemon text, error messages or a whole unvalidated reply.
TEMPERATURE_REPLY = re.compile(TEMPERATURE.pattern + r"(?:;[0-9]{1,5})?;(?:" + "|".join(SENSOR_STATUS) + ")")


def measurement(field: Field, read_at: str | None, raw: str | None = None) -> dict:
    item = {
        "register": field.register, "unit": field.unit, "value": None,
        "source": "ebusd_bai_cache", "observed_at": None, "read_at": read_at,
        "freshness_verified": False, "quality": "disabled" if read_at is None else "unavailable",
        "reason": None, "raw_status": None, "raw_reply": None,
    }
    if field.register == "FlowTempDesired":
        item["target_reference"] = "unknown"
    if read_at is None or raw is None:
        return item
    if isinstance(raw, str) and (not raw.strip() or raw == "-" or raw.startswith("ERR:")):
        return item
    first, reason, token = parse_reply(field.register, raw)
    item["raw_status"] = token
    if token and TEMPERATURE_REPLY.fullmatch(raw):
        item["raw_reply"] = raw
    if first is not None:
        try:
            item["value"] = _decode_value(field, first)
            item["quality"] = "cache_unverified"
            return item
        except ValueError:
            reason = "invalid-value"
    item.update(quality="invalid", reason=reason)
    return item


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def capture(*, bus_enabled: bool, reader: Callable[[str], str],
            now: datetime | None = None, clock: Callable[[], datetime] = utc_now) -> dict:
    """Timestamp query starts separately. 'now' freezes all clocks for fixtures."""
    def stamp():
        instant = now if now is not None else clock()
        if instant.tzinfo is None:
            raise ValueError("clock must be timezone-aware")
        return instant.astimezone(timezone.utc).isoformat()

    started = stamp()
    captured = {}
    for field in FIELDS:
        read_at = stamp() if bus_enabled else None
        raw = None
        if bus_enabled:
            try:
                raw = reader(field.register)
            except OSError:
                pass
            except (ValueError, TypeError):
                raw = "?"  # malformed framing or encoding
        captured[field.name] = measurement(field, read_at, raw)
    return {
        "schema_version": 2, "kind": "read_only_bai_cache",
        "bus_enabled": bool(bus_enabled), "sampled_at": started, "completed_at": stamp(),
        "data_freshness_verified": False, "measurements": captured,
    }


def legacy_schema1(snapshot: dict) -> dict:
    """Project a schema-2 producer/validated bridge batch onto the old read-only shape.

    Never report the unknown-reference boiler target as a flow temperature.
    No extra cache query or physical freshness claim is introduced.
    """
    keys = ("register", "value", "unit", "quality", "source", "observed_at",
            "read_at", "freshness_verified")
    measurements = {}
    for field in FIELDS:
        item = snapshot["measurements"][field.name]
        legacy = {key: item[key] for key in keys}
        name = field.name
        if name == "boiler_target_c":
            name = "flow_target_c"
            legacy.update(value=None, quality="unavailable" if snapshot["bus_enabled"] else "disabled")
        measurements[name] = legacy
    return {"schema_version": 1, "kind": snapshot["kind"],
            "bus_enabled": snapshot["bus_enabled"], "sampled_at": snapshot["sampled_at"],
            "data_freshness_verified": False, "measurements": measurements}


def legacy_values(snapshot: dict) -> dict:
    """Compatibility-only flat diagnostic values; no freshness is claimed."""
    return {
        field.register: str(snapshot["measurements"][field.name]["value"])
        for field in FIELDS
        if snapshot["measurements"][field.name]["quality"] == "cache_unverified"
    }


def validate_snapshot(data: dict, bus_enabled: bool) -> datetime:
    """Only accept a complete, internally consistent batch from this profile."""
    require(data.keys() == {"schema_version", "kind", "bus_enabled", "sampled_at", "completed_at",
                            "data_freshness_verified", "measurements"})
    require(type(data["schema_version"]) is int and data["schema_version"] == 2
            and data["kind"] == "read_only_bai_cache" and data["bus_enabled"] is bus_enabled
            and data["data_freshness_verified"] is False)
    start, end = timestamp_utc(data["sampled_at"]), timestamp_utc(data["completed_at"])
    require(start <= end)
    items = data["measurements"]
    require(isinstance(items, dict) and set(items) == {f.name for f in FIELDS})
    previous = start
    for field in FIELDS:
        item = items[field.name]
        require(isinstance(item, dict) and item.get("freshness_verified") is False)
        if not bus_enabled:
            require(item == measurement(field, None))
            continue
        read = timestamp_utc(item.get("read_at"))
        require(previous <= read <= end)
        previous = read
        expected = measurement(field, item["read_at"])
        require(expected.keys() == item.keys())
        raw = item["raw_reply"]
        if raw is not None:
            require(isinstance(raw, str) and len(raw) <= 128 and TEMPERATURE_REPLY.fullmatch(raw))
            expected = measurement(field, item["read_at"], raw)
        elif item["quality"] == "invalid":
            require(item["reason"] in ("invalid-layout", "missing-value", "invalid-value",
                    "missing-status", "unknown-status", "invalid-mirror", "sensor-circuit", "sensor-cutoff"))
            token = item["raw_status"]
            if token is not None:
                require(field.register in ("FlowTemp", "ReturnTemp")
                        and isinstance(token, str) and token in SENSOR_STATUS)
                status = SENSOR_STATUS[token]
                if status == "ok":
                    require(item["reason"] in ("invalid-value", "invalid-mirror"))
                else:
                    require(item["reason"] == "sensor-" + status)
            else:
                require(item["reason"] not in ("sensor-circuit", "sensor-cutoff", "invalid-mirror"))
            expected.update(quality="invalid", reason=item["reason"], raw_status=token)
        elif item["quality"] == "cache_unverified":
            require(field.register not in ("FlowTemp", "ReturnTemp"))
            value = item["value"]
            if field.kind == "switch":
                require(value in ("off", "on"))
            else:
                require(type(value) in (int, float) and field.minimum <= value <= field.maximum)
                require(field.kind != "integer" or type(value) is int)
            expected.update(quality="cache_unverified", value=value)
        require(type(item["value"]) is not bool and item == expected)
    return start
