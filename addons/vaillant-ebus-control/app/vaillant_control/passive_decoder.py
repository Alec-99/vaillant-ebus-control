#!/usr/bin/env python3
"""Offline-only evidence decoder for pinned ebusd byte-log ZIP snapshots.

No sockets, MQTT, HA, bus operations, code loading, archive extraction, or
runtime configuration. Default output is aggregate counts only.
"""
import argparse
from collections import Counter
from datetime import datetime, date
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
from zipfile import ZipFile, ZIP_STORED, BadZipFile

PIN = "38db2d28bd5622cadb6078c1662c6f7da5cef891"
PROFILE_PIN = "8f6e45a67c9e02ffb21be0479d2c71dddf4f1143"
NAMES = ("ebus-raw.log", "ebus-raw.log.old")
MANIFEST_LIMIT = 16384
LOG_LIMIT = 4096 * 1024 + 29
ZIP_LIMIT = 2 * LOG_LIMIT + MANIFEST_LIMIT + 8192
MAX_SEGMENT = 256
MAX_OUTPUT_RECORDS = 10000
RECORD = re.compile(rb"([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}) ([<>])([0-9a-f]{2}) \n")
PUBLIC_READS = {(0xb5, 0x11, b"\x01"): ("Status01Evidence9", 9),
                (0xb5, 0x11, b"\x02"): ("Status02", 5),
                (0xb5, 0x04, b"\x00"): ("DateTime", 10)}


class Refused(ValueError):
    """Invalid or unsupported evidence; no private data in error text."""


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Refused("duplicate manifest keys")
    return result


def _manifest_constant(_):
    raise Refused("nonfinite manifest field")


def _member(z, info, limit):
    mode = (info.external_attr >> 16) & 0xFFFF
    if (info.is_dir() or info.flag_bits & 1 or info.compress_type != ZIP_STORED
            or info.file_size < 0 or info.file_size > limit
            or info.compress_size != info.file_size
            or stat.S_IFMT(mode) not in (0, stat.S_IFREG)):
        raise Refused("unsupported, unsafe or oversized ZIP member")
    with z.open(info) as stream:
        data = stream.read(limit + 1)
    if len(data) != info.file_size:
        raise Refused("ZIP member size mismatch")
    return data


def open_archive(blob):
    if type(blob) is not bytes or len(blob) > ZIP_LIMIT:
        raise Refused("archive exceeds input bound")
    try:
        with ZipFile(BytesIO(blob)) as z:
            infos = z.infolist()
            names = [i.filename for i in infos]
            expected = {"manifest.json", NAMES[0]}
            if NAMES[1] in names:
                expected.add(NAMES[1])
            if len(names) != len(expected) or set(names) != expected:
                raise Refused("unexpected, duplicated or missing ZIP member")
            manifest = json.loads(_member(z, z.getinfo("manifest.json"), MANIFEST_LIMIT),
                                  object_pairs_hook=_unique_pairs, parse_constant=_manifest_constant)
            if (not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int
                    or manifest["schema_version"] != 1 or manifest.get("producer_commit") != PIN):
                raise Refused("unsupported native archive provenance")
            files = manifest.get("files")
            if not isinstance(files, list) or len(files) != len(expected) - 1:
                raise Refused("invalid manifest file list")
            seen = set(); result = []
            for item in files:
                if not isinstance(item, dict):
                    raise Refused("invalid manifest file record")
                name = item.get("file")
                if not isinstance(name, str) or name not in NAMES or name not in expected or name in seen:
                    raise Refused("manifest file identity mismatch")
                seen.add(name)
                for key in ("bytes", "received_symbol_records", "sent_symbol_records"):
                    if type(item.get(key)) is not int or item[key] < 0:
                        raise Refused("invalid manifest count")
                data = _member(z, z.getinfo(name), LOG_LIMIT)
                if len(data) != item["bytes"] or sha256(data).hexdigest() != item.get("sha256"):
                    raise Refused("native file digest or length mismatch")
                if len(data) % 29:
                    raise Refused("native byte-log record truncated")
                wire = bytearray()
                received = sent = 0
                for pos in range(0, len(data), 29):
                    row = RECORD.fullmatch(data[pos:pos+29])
                    if not row:
                        raise Refused("non-native byte-log record")
                    try:
                        datetime.strptime(row[1].decode("ascii"), "%Y-%m-%d %H:%M:%S.%f")
                    except ValueError as exc:
                        raise Refused("native timestamp malformed") from exc
                    received += row[2] == b"<"; sent += row[2] == b">"
                    wire.append(int(row[3], 16))
                if (received, sent) != (item["received_symbol_records"], item["sent_symbol_records"]):
                    raise Refused("native direction counts mismatch")
                if sent:
                    raise Refused("sent-direction records present; monitor-only decode refused")
                result.append((name, item["sha256"], data, bytes(wire)))
            return result
    except (BadZipFile, UnicodeError, json.JSONDecodeError, RuntimeError, NotImplementedError, RecursionError, OverflowError) as exc:
        raise Refused("malformed or unsupported ZIP or manifest") from exc


def _lookup(a):
    for _ in range(8):
        a = ((a << 1) ^ (0x9b if a & 128 else 0)) & 255
    return a


TABLE = tuple(_lookup(i) for i in range(256))


def crc_wire(raw):
    c = 0
    for value in raw:
        c = TABLE[c] ^ value
    return c


def _tokens(segment):
    result = []; i = 0
    while i < len(segment):
        value = segment[i]; start = i; i += 1
        if value == 0xa9:
            if i == len(segment) or segment[i] not in (0, 1):
                raise Refused("escape")
            value = 0xa9 + segment[i]; i += 1
        if value == 0xaa and i - start == 1:
            raise Refused("unescaped synchronization symbol")
        result.append((value, start, i))
    return result


def _master(a):
    return a >> 4 in (0, 1, 3, 7, 15) and a & 15 in (0, 1, 3, 7, 15)


def classify(segment):
    if len(segment) > MAX_SEGMENT:
        return "oversized_segment", None
    try:
        t = _tokens(segment)
    except Refused:
        return "escape_error", None
    v = bytes(x[0] for x in t)
    if len(v) < 6:
        return "short_segment", None
    if not _master(v[0]) or v[1] in (0xa9, 0xaa) or t[0][2] != 1 or t[1][2] != 2:
        return "invalid_address", None
    n = 5 + v[4]
    if v[4] > 24 or len(v) < n + 1:
        return "command_width_invalid_or_truncated", None
    if crc_wire(segment[:t[n][1]]) != v[n]:
        return "command_crc_invalid", None
    result = {"master_crc_valid": True}
    if v[1] == 0xfe:
        return ("broadcast_complete" if len(v) == n + 1 else "broadcast_trailing"), result
    if len(v) <= n + 1:
        return "missing_command_ack", result
    if v[n + 1] != 0:
        return "command_ack_invalid", result
    if _master(v[1]):
        return ("master_master_complete" if len(v) == n + 2 else "master_master_trailing"), result
    rs = n + 2
    if len(v) <= rs:
        return "missing_response", result
    end = rs + 1 + v[rs]
    if v[rs] > 24 or len(v) <= end:
        return "response_width_invalid_or_truncated", result
    if crc_wire(segment[t[rs][1]:t[end][1]]) != v[end]:
        return "response_crc_invalid", result
    if len(v) <= end + 1:
        return "missing_response_ack", result
    if v[end + 1] != 0:
        return "response_ack_invalid", result
    if len(v) != end + 2:
        return "response_trailing", result
    if v[1] == 8:
        matched = PUBLIC_READS.get((v[2], v[3], v[5:n]))
        if matched:
            family, expected_width = matched
            result["family"] = family
            if end - rs - 1 == expected_width:
                result["response"] = v[rs+1:end]
            else:
                result["width_mismatch"] = True
    return "master_slave_complete", result


def value(v, quality="type_valid"):
    return {"value": v, "quality": quality}


def uch(x, limit=254):
    return value(None, "unavailable") if x == 255 else value(x) if x <= limit else value(None, "invalid_type")


def d1c(x):
    return value(None, "unavailable") if x == 255 else value(x / 2) if x <= 200 else value(None, "invalid_type")


def d2b(x):
    n = int.from_bytes(x, "little", signed=True)
    return value(None, "unavailable") if n == -32768 else value(n / 256)


def bcd(x):
    if x == 255: return None
    if x >> 4 > 9 or x & 15 > 9: raise ValueError
    return (x >> 4)*10 + (x & 15)


def bti(x):
    try:
        v = [bcd(y) for y in x[::-1]]
        if None in v: return value(None, "unavailable")
        h, m, s = v
        if h >= 24 or m >= 60 or s >= 60: raise ValueError
        return value(f"{h:02d}:{m:02d}:{s:02d}")
    except ValueError:
        return value(None, "invalid_type")


def bda(x):
    try:
        d,m,y = (bcd(x[i]) for i in (0, 1, 3))
        if None in (d,m,y) or d == 0 or m == 0: return value(None, "unavailable")
        day = date(2000+y,m,d)
        if x[2] != day.isoweekday(): return value(None, "weekday_unconfirmed")
        return value(day.isoformat())
    except ValueError:
        return value(None, "invalid_type")


def decode(family, b):
    # Caller already verified exact width, identity, CRC and both ACKs.
    if family == "Status01Evidence9" and len(b) == 9:
        return {"flow_historical_c": d1c(b[0]), "return_historical_c": d1c(b[1]),
                "outside_historical_c": d2b(b[2:4]), "dhw_historical_c": d1c(b[4]),
                "storage_historical_c": d1c(b[5]), "legacy_state_code": uch(b[6])}
    if family == "Status02" and len(b) == 5:
        return {"hwcmode_documented_code": uch(b[0],3), "maximum_1_documented_c": uch(b[1]),
                "current_1_documented_c": d1c(b[2]), "maximum_2_documented_c": uch(b[3]),
                "current_2_documented_c": d1c(b[4])}
    if family == "DateTime" and len(b) == 10:
        return {"dcfstate_documented_code": uch(b[0],3), "clock_documented": bti(b[1:4]),
                "date_documented": bda(b[4:8]), "temperature_documented_c": d2b(b[8:10])}
    raise Refused("unsupported response layout")


def analyze(blob, *, collect_records=False):
    files = open_archive(blob)
    summary = Counter(); families = Counter(); quality = Counter(); records = []
    provenance = sha256(blob).hexdigest()
    for name,digest,data,wire in files:
        summary["files"] += 1; summary["received_symbols"] += len(wire)
        start = None
        for i,b in enumerate(wire):
            if b != 0xaa:
                continue
            if start is None:
                summary["pre_sync_symbols"] += i
            elif i > start:
                summary["nonempty_delimited_segments"] += 1
                kind, result = classify(wire[start:i])
                summary[kind] += 1
                if result and result["master_crc_valid"]:
                    summary["master_crc_valid"] += 1
                if result and "family" in result:
                    family = result["family"]
                    if result.get("width_mismatch"):
                        families[family + ":refused_width"] += 1
                    elif "response" in result:
                        fields = decode(family,result["response"])
                        families[family] += 1
                        for field,item in fields.items():
                            quality[f"{family}.{field}.{item['quality']}"] += 1
                        if collect_records:
                            if len(records) >= MAX_OUTPUT_RECORDS:
                                raise Refused("decoded-record output bound exceeded")
                            records.append({
                                "schema_version": 1, "record_kind": "offline_experimental_decode",
                                "runtime_approved": False, "physical_accuracy_verified": False,
                                "semantic_validation": "legacy_decoder_agreement_only" if family=="Status01Evidence9"
                                                       else "documented_layout_type_checks_only",
                                "public_profile_commit": PROFILE_PIN, "source_archive_sha256": provenance,
                                "source_native_file": name, "source_native_sha256": digest,
                                "native_record_start_1based": start+1, "native_record_end_1based": i,
                                "native_receipt_start_local_unzoned": data[start*29:start*29+23].decode("ascii"),
                                "native_receipt_end_local_unzoned": data[(i-1)*29:(i-1)*29+23].decode("ascii"),
                                "physical_sample_time": None, "family": family,
                                "ignored_uninterpreted_tail_bytes": 2 if family=="Status01Evidence9" else 0,
                                "fields": fields,
                            })
            start = i+1
        if start is None:
            summary["no_initial_syn_symbols"] += len(wire)
        else:
            summary["post_last_sync_symbols"] += len(wire)-start
    return {"schema_version":1,"kind":"offline_experimental_summary",
            "source_archive_sha256":provenance,"producer_commit":PIN,
            "public_profile_commit":PROFILE_PIN,"runtime_approved":False,
            "capture_complete":None,"dropped_symbols":None,
            "physical_accuracy_verified":False,"counts":dict(summary),
            "decoded_families":dict(families),"field_quality_counts":dict(quality)}, records


def read_local(path):
    flags = os.O_RDONLY | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_NONBLOCK",0)
    fd = os.open(path,flags)
    with os.fdopen(fd,"rb") as fp:
        info = os.fstat(fp.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > ZIP_LIMIT:
            raise Refused("input is not a bounded regular ZIP file")
        data = fp.read(ZIP_LIMIT+1)
        if len(data) != info.st_size:
            raise Refused("input changed or exceeds bound")
    return data


def write_jsonl(path, rows):
    # Exclusive: never overwrite existing file. Local output contains private values.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd,"w",encoding="utf-8",newline="\n") as fp:
        for row in rows:
            fp.write(json.dumps(row,separators=(",",":"),allow_nan=False)+"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive",type=Path)
    parser.add_argument("--private-jsonl",type=Path,
                        help="Explicit new local output with private decoded values, never auto-uploaded.")
    args=parser.parse_args()
    try:
        summary,rows=analyze(read_local(args.archive),collect_records=args.private_jsonl is not None)
        if args.private_jsonl is not None:
            write_jsonl(args.private_jsonl,rows)
        print(json.dumps(summary,indent=2,sort_keys=True,allow_nan=False))
    except (Refused,OSError) as exc:
        # File-related OS errors may carry a private path. Do not echo them.
        parser.exit(2, "Refused: "+(str(exc) if isinstance(exc,Refused) else "local file access failed")+"\n")


if __name__=="__main__":
    main()
