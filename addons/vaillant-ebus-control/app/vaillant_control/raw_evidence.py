"""Bounded native byte-log snapshots and private file handling.

The pure archive contract preserves the source bytes without reconstructing frames.
Runtime access is restricted to fixed private files and explicit Ingress export.
"""
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import re
from zipfile import ZIP_STORED, ZipFile, ZipInfo

PINNED_EBUSD = "38db2d28bd5622cadb6078c1662c6f7da5cef891"
# Proposed 4096 KiB native rotation per file plus one 29-byte record.
# Reject independently at this boundary; native rotation itself is not a hard cap.
MAX_NATIVE_BYTES = 4096 * 1024 + 29
RECORD = re.compile(rb"([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}) ([<>])([0-9a-f]{2}) \n")


def _safe_snapshot(name: str, data: bytes) -> dict:
    if type(data) is not bytes or len(data) > MAX_NATIVE_BYTES:
        raise ValueError("native snapshot missing or exceeds export bound")
    received = sent = 0
    # Native pinned enhanced transport reports one symbol per callback.
    # Require the exact full record (including source newline and spacing).
    for pos in range(0, len(data), 29):
        row = data[pos:pos + 29]
        match = RECORD.fullmatch(row)
        if not match:
            raise ValueError("incomplete or non-native raw record; retry stable snapshot")
        try:
            datetime.strptime(match[1].decode("ascii"), "%Y-%m-%d %H:%M:%S.%f")
        except ValueError as exc:
            raise ValueError("invalid native receipt clock") from exc
        received += match[2] == b"<"
        sent += match[2] == b">"
    return {"file": name, "bytes": len(data), "sha256": sha256(data).hexdigest(),
            "received_symbol_records": received, "sent_symbol_records": sent}


def archive_native_snapshots(*, enabled: bool = False, admin_authorized: bool = False,
                             explicit_download: bool = False, current: bytes,
                             previous: bytes | None = None,
                             snapshot_at: datetime) -> bytes:
    """Return exact native log file(s) packed with an explanatory manifest.

    Boolean gates are a pure contract, NOT an authentication implementation.
    No filenames/paths are caller-selectable. No output when disabled, denied,
    malformed, incomplete, oversized, or when no data was supplied.
    """
    if enabled is not True or admin_authorized is not True or explicit_download is not True:
        raise PermissionError("opt-in explicit administrator download required")
    if not isinstance(snapshot_at, datetime) or snapshot_at.tzinfo is None or snapshot_at.utcoffset() is None:
        raise ValueError("timezone-aware snapshot receipt required")
    files = [("ebus-raw.log", current)]
    if previous is not None:
        # Keep files separate: a restarted producer may leave an older .old.
        files.append(("ebus-raw.log.old", previous))
    metadata = [_safe_snapshot(name, data) for name, data in files]
    if not any(item["bytes"] for item in metadata):
        raise ValueError("no native symbol records available")
    manifest = {
        "schema_version": 1,
        "producer": "ebusd 26.1",
        "producer_commit": PINNED_EBUSD,
        "record_kind": "native byte-log symbol records, unmodified",
        "snapshot_received_at_utc": snapshot_at.astimezone(timezone.utc).isoformat(),
        "snapshot_timestamp_kind": "export request receipt, before reading files; not capture or device time",
        "native_timestamp": "daemon-local wall clock milliseconds, timezone unspecified; not physical telegram time",
        "direction": "< received; > sent as reported by daemon (unexpected in monitor mode)",
        "physical_frames_verified": False,
        "capture_complete": None,
        "capture_gaps_or_dropped_records": None,
        "retention": "native current and optional .old kept separately; generation and ordering across files unverified; earlier rotations/restarts may overwrite",
        "scope": "recognized eBUS symbol callbacks from adapter; not analog capture, transport/config traffic, or verified full frames",
        "files": metadata,
    }
    out = BytesIO()
    with ZipFile(out, "w", compression=ZIP_STORED) as archive:
        for name, data in [*files, ("manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())]:
            member = ZipInfo(name)
            member.external_attr = 0o600 << 16
            archive.writestr(member, data)
    return out.getvalue()

# Runtime integration: fixed private directory, no user-controlled path.
import os
import stat
from contextlib import contextmanager
from pathlib import Path

DATA_ROOT = Path('/data')
CAPTURE_DIR = 'raw-ebus-preview'
CURRENT = 'ebus-raw.log'
PREVIOUS = 'ebus-raw.log.old'
NATIVE_ROTATION_KIB = 4096
MIN_FREE_BYTES = 64 * 1024 * 1024
RAW_LOG_PATH = DATA_ROOT / CAPTURE_DIR / CURRENT
SUPERVISOR_PEER = '172.30.32.2'


def admin_ingress(peer, headers):
    """Only a current Supervisor-proxied authenticated administrator."""
    if peer != SUPERVISOR_PEER:
        return False
    identities = headers.get_all('X-Remote-User-Id') or []
    groups = headers.get_all('X-Remote-User-Groups') or []
    if len(identities) != 1 or len(groups) != 1:
        return False
    if not re.fullmatch(r'[0-9a-f]{32}', identities[0]) or len(groups[0]) > 512:
        return False
    group_list = groups[0].split(',')
    return (len(group_list) == len(set(group_list)) and
            all(re.fullmatch(r'[a-z0-9-]{1,64}', item) for item in group_list) and
            'system-admin' in group_list)


@contextmanager
def private_directory(*, create=False):
    """Open fixed owned private directory via non-following directory descriptors."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    root_fd = os.open(DATA_ROOT, flags)
    try:
        root_info = os.fstat(root_fd)
        if root_info.st_uid != os.geteuid() or root_info.st_mode & 0o022:
            raise ValueError('unsafe add-on data directory')
        if create:
            try:
                os.mkdir(CAPTURE_DIR, mode=0o700, dir_fd=root_fd)
            except FileExistsError:
                pass
        fd = os.open(CAPTURE_DIR, flags, dir_fd=root_fd)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError('unsafe private capture directory')
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(root_fd)


def _checked_stat(fd, name, optional=False):
    assert name in (CURRENT, PREVIOUS)
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        if optional:
            return None
        raise
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600 or
            info.st_size > MAX_NATIVE_BYTES):
        raise ValueError('unsafe or oversized native log')
    return info


def prepare_capture():
    """Validate opt-in storage before opening the adapter; native rotation is soft."""
    with private_directory(create=True) as fd:
        if set(os.listdir(fd)) - {CURRENT, PREVIOUS}:
            raise ValueError('unexpected private capture storage content')
        for name in (CURRENT, PREVIOUS):
            _checked_stat(fd, name, optional=True)
        fs = os.fstatvfs(fd)
        if fs.f_bavail * fs.f_frsize < MIN_FREE_BYTES:
            raise ValueError('insufficient free space for supervised capture preview')


def _identity(info):
    return None if info is None else (info.st_dev, info.st_ino, info.st_size,
                                      info.st_mtime_ns, info.st_ctime_ns, info.st_nlink,
                                      info.st_mode, info.st_uid)


def _read_exact(fd, name, initial):
    if initial is None:
        return None
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    f = os.open(name, flags, dir_fd=fd)
    try:
        if _identity(os.fstat(f)) != _identity(initial):
            raise ValueError('capture changed before read')
        with os.fdopen(f, 'rb', closefd=False) as reader:
            data = reader.read(MAX_NATIVE_BYTES + 1)
        if len(data) != initial.st_size or _identity(os.fstat(f)) != _identity(initial):
            raise ValueError('capture changed during read')
        return data
    finally:
        os.close(f)


def capture_archive(*, enabled, authorized, snapshot_at):
    """Explicit fixed-file export, reject changed generation and incomplete bytes."""
    if enabled is not True or authorized is not True:
        raise PermissionError('administrator opt-in required')
    with private_directory() as fd:
        names = (CURRENT, PREVIOUS)
        before = [_checked_stat(fd, name, optional=name == PREVIOUS) for name in names]
        current, previous = [_read_exact(fd, name, info) for name, info in zip(names, before)]
        after = [_checked_stat(fd, name, optional=name == PREVIOUS) for name in names]
        if [_identity(info) for info in before] != [_identity(info) for info in after]:
            raise ValueError('capture rotated during snapshot')
    return archive_native_snapshots(enabled=True, admin_authorized=True, explicit_download=True,
                                    current=current, previous=previous, snapshot_at=snapshot_at)
