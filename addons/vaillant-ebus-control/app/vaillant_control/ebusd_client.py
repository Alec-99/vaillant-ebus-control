"""Whitelisted, read-only localhost ebusd TCP diagnostics. No write API."""
from __future__ import annotations
import re
import socket

ALLOWED = {"FlowTemp", "ReturnTemp", "FlowTempDesired", "Flame", "WP",
           "Statenumber", "ModulationDesired", "RemainingBoilerblocktime"}


def request(command: str, host: str = "127.0.0.1", port: int = 8888) -> str:
    if command not in ALLOWED:
        raise ValueError("Unapproved ebusd request")
    with socket.create_connection((host, port), timeout=2.0) as connection:
        connection.settimeout(2.0)
        connection.sendall(f"read -c bai {command}\n".encode("ascii"))
        chunks = []
        size = 0
        while size < 4096:
            part = connection.recv(min(512, 4096 - size))
            if not part:
                break
            chunks.append(part)
            size += len(part)
            if b"\n" in part:
                break
        line, newline, tail = b"".join(chunks).partition(b"\n")
        if not newline or tail.strip():
            raise ValueError("Incomplete or multiple cache replies")
        return line.removesuffix(b"\r").decode("utf-8")


TEMPERATURE = re.compile(r"[+-]?[0-9]{1,5}(?:\.[0-9]{1,8})?")
SENSOR_STATUS = {"ok": "ok", "0": "ok", "circuit": "circuit", "85": "circuit",
                 "cutoff": "cutoff", "170": "cutoff"}


def parse_reply(command: str, raw: str) -> tuple[str | None, str | None, str | None]:
    """First field, rejection reason and bounded original sensor status token."""
    if command not in ALLOWED:
        raise ValueError("Unapproved register")
    if not isinstance(raw, str) or len(raw) > 128 or not raw.isascii() or not raw.isprintable():
        return None, "invalid-layout", None
    parts = raw.split(";")
    if command not in ("FlowTemp", "ReturnTemp"):
        if not parts[0] or parts[0] == "-" or parts[0].startswith("ERR:"):
            return None, "missing-value", None
        # Single-value rows also accept the legacy synthetic ;ok suffix.
        if parts[1:] not in ([], ["ok"]):
            return None, "invalid-layout", None
        return parts[0], None, None
    count = 2 if command == "FlowTemp" else 3
    if len(parts) < count or not parts[count - 1]:
        return None, "missing-status", None
    if len(parts) != count:
        return None, "invalid-layout", None
    token = parts[-1]
    status = SENSOR_STATUS.get(token)
    if status is None:
        return None, "unknown-status", None
    if status != "ok":
        return None, "sensor-" + status, token
    if not TEMPERATURE.fullmatch(parts[0]):
        return None, "invalid-value", token
    if count == 3 and (not re.fullmatch(r"[0-9]{1,5}", parts[1]) or int(parts[1]) > 65535):
        return None, "invalid-mirror", token
    return parts[0], None, token


def safe_value(command: str, raw: str) -> str | None:
    return parse_reply(command, raw)[0]
