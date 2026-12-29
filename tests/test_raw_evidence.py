"""Pure synthetic byte-log envelope contract; no real bus frames or sockets."""
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import unittest
from zipfile import ZipFile

from vaillant_control.raw_evidence import archive_native_snapshots, MAX_NATIVE_BYTES, PINNED_EBUSD

CLOCK = datetime(2026, 12, 29, 1, 23, 45, tzinfo=timezone.utc)
# Synthetic individual symbol records, not a reconstruction of actual bus frames.
CUR = b"2026-12-29 01:23:45.678 <aa \n2026-12-29 01:23:45.680 <00 \n"
OLD = b"2026-12-29 01:23:44.001 <a9 \n2026-12-29 01:23:44.003 >12 \n"


def download(**changes):
    base = dict(enabled=True, admin_authorized=True, explicit_download=True,
                current=CUR, previous=OLD, snapshot_at=CLOCK)
    base.update(changes)
    return archive_native_snapshots(**base)


class ExportContractTests(unittest.TestCase):
    def test_exact_native_files_with_separate_identity_and_unknown_coverage(self):
        with ZipFile(BytesIO(download())) as archive:
            self.assertEqual(archive.namelist(), ["ebus-raw.log", "ebus-raw.log.old", "manifest.json"])
            self.assertEqual(archive.read("ebus-raw.log"), CUR)
            self.assertEqual(archive.read("ebus-raw.log.old"), OLD)
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["producer_commit"], PINNED_EBUSD)
            self.assertEqual(manifest["snapshot_received_at_utc"], CLOCK.isoformat())
            self.assertIn("before reading files", manifest["snapshot_timestamp_kind"])
            self.assertFalse(manifest["physical_frames_verified"])
            self.assertIsNone(manifest["capture_complete"])
            self.assertIsNone(manifest["capture_gaps_or_dropped_records"])
            self.assertIn("timezone unspecified", manifest["native_timestamp"])
            self.assertIn("generation and ordering across files unverified", manifest["retention"])
            for data, item in zip((CUR, OLD), manifest["files"]):
                self.assertEqual(item["bytes"], len(data))
                self.assertEqual(item["sha256"], sha256(data).hexdigest())
            self.assertEqual(manifest["files"][0]["received_symbol_records"], 2)
            self.assertEqual(manifest["files"][0]["sent_symbol_records"], 0)
            self.assertEqual(manifest["files"][1]["sent_symbol_records"], 1)

    def test_opt_in_and_explicit_authorization_gates(self):
        with self.assertRaises(PermissionError):
            archive_native_snapshots(current=CUR, snapshot_at=CLOCK)
        for key in ("enabled", "admin_authorized", "explicit_download"):
            for value in (False, None, 1, "true"):
                with self.subTest(key=key, value=value), self.assertRaises(PermissionError):
                    download(**{key: value})

    def test_no_unknown_text_partial_records_or_wrong_native_mode(self):
        for bad in (
            CUR[:-1],
            CUR + b"2026-12-29 01:23:45.679 <",
            b"2026-12-29 01:23:45.678 password=sensitive\n",
            b"2026-12-29 01:23:45.678 <0012\n",
            b"2026-12-29 01:23:45.678 <AA \n",
            b"2026-12-32 01:23:45.678 <aa \n",
            b"2026-12-29 01:23:45.678 <aa aa \n",
            "not bytes", bytearray(CUR), None,
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                download(current=bad)

    def test_independent_byte_cap_and_aware_receipt(self):
        with self.assertRaisesRegex(ValueError, "exceeds export bound"):
            download(current=b"x" * (MAX_NATIVE_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "exceeds export bound"):
            download(previous=b"x" * (MAX_NATIVE_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            download(snapshot_at=CLOCK.replace(tzinfo=None))

    def test_empty_current_after_rotation_and_missing_previous(self):
        with ZipFile(BytesIO(download(current=b""))) as archive:
            self.assertEqual(archive.read("ebus-raw.log"), b"")
            self.assertEqual(archive.read("ebus-raw.log.old"), OLD)
        with ZipFile(BytesIO(download(previous=None))) as archive:
            self.assertNotIn("ebus-raw.log.old", archive.namelist())
        with self.assertRaisesRegex(ValueError, "no native symbol records"):
            download(current=b"", previous=None)


if __name__ == "__main__":
    unittest.main()

# Runtime entrypoints are exercised with temporary fixture files and fake
# HTTP handlers only. No listener/adapter/broker or actual household evidence.
import os
import threading
from email.message import Message
from unittest.mock import Mock
import pytest
from vaillant_control import raw_evidence as raw
from vaillant_control.settings import Settings
from run_ebusd import build_args
from web_server import IngressHandler, ReadOnlyState


def _headers(groups='system-admin', identity='a' * 32):
    headers = Message()
    if identity is not None:
        headers['X-Remote-User-Id'] = identity
    if groups is not None:
        headers['X-Remote-User-Groups'] = groups
    return headers


def test_raw_capture_opt_in_and_exact_addition():
    assert Settings.from_mapping({}).raw_capture is False
    assert build_args(Settings(), None) is None
    for data in ({'raw_capture': True}, {'raw_capture': 'true'}, {'raw_capture': 1},
                 {'enable_bus': False, 'raw_capture': True}):
        with pytest.raises(ValueError):
            Settings.from_mapping(data)
    opts = {'enable_bus': True, 'network_device': 'enh:192.0.2.128:9999'}
    initial = build_args(Settings.from_mapping(opts), None)
    assert not any('lograw' in value for value in initial)
    actual = build_args(Settings.from_mapping({**opts, 'raw_capture': True}), None)
    assert actual == initial + ['--lograwdata=bytes', '--lograwdatafile=/data/raw-ebus-preview/ebus-raw.log',
                                '--lograwdatasize=4096']
    assert '--readonly' in actual and '--pollinterval=0' in actual
    assert not any('--scanconfig' in arg or 'SetMode' in arg for arg in actual)


def setup_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(raw, 'DATA_ROOT', tmp_path)
    raw.prepare_capture()
    directory = tmp_path / raw.CAPTURE_DIR
    assert directory.stat().st_mode & 0o777 == 0o700
    return directory


def _file(directory, name, data):
    path = directory / name
    path.write_bytes(data)
    path.chmod(0o600)
    return path


def test_private_native_files_and_exact_snapshot(tmp_path, monkeypatch):
    folder = setup_directory(tmp_path, monkeypatch)
    _file(folder, raw.CURRENT, CUR)
    _file(folder, raw.PREVIOUS, OLD)
    raw.prepare_capture()
    body = raw.capture_archive(enabled=True, authorized=True, snapshot_at=CLOCK)
    assert body == download()
    assert (folder / raw.CURRENT).read_bytes() == CUR
    assert (folder / raw.PREVIOUS).read_bytes() == OLD


def test_startup_rejects_non_private_directory_and_files(tmp_path, monkeypatch):
    folder = setup_directory(tmp_path, monkeypatch)
    folder.chmod(0o755)
    with pytest.raises(ValueError): raw.prepare_capture()
    folder.chmod(0o700)
    path = _file(folder, raw.CURRENT, CUR)
    path.chmod(0o644)
    with pytest.raises(ValueError): raw.prepare_capture()
    path.chmod(0o600)
    os.link(path, folder / raw.PREVIOUS)
    with pytest.raises(ValueError): raw.prepare_capture()
    (folder / raw.PREVIOUS).unlink()
    path.unlink()
    path.symlink_to(tmp_path / 'not-a-log')
    with pytest.raises(ValueError): raw.prepare_capture()
    path.unlink()
    os.mkfifo(path, 0o600)
    with pytest.raises(ValueError): raw.prepare_capture()
    path.unlink()
    folder.rmdir()
    folder.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError): raw.prepare_capture()


def test_startup_rejects_storage_limits(tmp_path, monkeypatch):
    folder = setup_directory(tmp_path, monkeypatch)
    path = _file(folder, raw.CURRENT, CUR)
    with path.open('ab') as fp: fp.truncate(raw.MAX_NATIVE_BYTES + 1)
    with pytest.raises(ValueError): raw.prepare_capture()
    path.unlink()
    (folder/'unrelated').write_text('fixture')
    with pytest.raises(ValueError): raw.prepare_capture()
    (folder/'unrelated').unlink()
    monkeypatch.setattr(raw.os, 'fstatvfs', lambda _: type('S', (), {'f_bavail': 1, 'f_frsize': 1})())
    with pytest.raises(ValueError): raw.prepare_capture()


def test_export_refuses_changed_partial_oversized_and_absent(tmp_path, monkeypatch):
    folder = setup_directory(tmp_path, monkeypatch)
    with pytest.raises(PermissionError): raw.capture_archive(enabled=False, authorized=True, snapshot_at=CLOCK)
    with pytest.raises(FileNotFoundError): raw.capture_archive(enabled=True, authorized=True, snapshot_at=CLOCK)
    path = _file(folder, raw.CURRENT, CUR[:-1])
    with pytest.raises(ValueError): raw.capture_archive(enabled=True, authorized=True, snapshot_at=CLOCK)
    path.write_bytes(CUR)
    read_exact = raw._read_exact
    def rotated(fd, name, info):
        data = read_exact(fd, name, info)
        if name == raw.CURRENT:
            path.rename(folder / raw.PREVIOUS)
            _file(folder, raw.CURRENT, CUR)
        return data
    monkeypatch.setattr(raw, '_read_exact', rotated)
    with pytest.raises(ValueError): raw.capture_archive(enabled=True, authorized=True, snapshot_at=CLOCK)


def test_admin_ingress_uses_exact_peer_and_headers():
    assert raw.admin_ingress(raw.SUPERVISOR_PEER, _headers())
    assert raw.admin_ingress(raw.SUPERVISOR_PEER, _headers('system-users,system-admin'))
    assert not raw.admin_ingress('127.0.0.1', _headers())
    for hdr in (_headers(None), _headers(identity=None), _headers('system-users'),
                _headers('system-adminx'), _headers('system-admin,system-admin'),
                _headers('system-admin, system-users'), _headers(identity='unknown')):
        assert not raw.admin_ingress(raw.SUPERVISOR_PEER, hdr)
    duplicate = _headers(); duplicate['x-remote-user-id'] = 'b' * 32
    assert not raw.admin_ingress(raw.SUPERVISOR_PEER, duplicate)
    duplicate = _headers(); duplicate['x-remote-user-groups'] = 'system-admin'
    assert not raw.admin_ingress(raw.SUPERVISOR_PEER, duplicate)


def _handler(*, path='/api/v1/raw-capture/download', peer=raw.SUPERVISOR_PEER,
             enabled=True, headers=None):
    h = object.__new__(IngressHandler)
    h.path = path; h.client_address = (peer, 1); h.headers = headers if headers is not None else _headers()
    h.state = ReadOnlyState(bus_enabled=True, raw_capture=enabled, clock=lambda: CLOCK)
    h.wfile = BytesIO(); h.connection = Mock(); h.send_response = Mock(); h.send_header = Mock(); h.end_headers = Mock()
    h.active_exports = threading.BoundedSemaphore(1)
    return h


def test_fake_ingress_exact_attachment_and_denial(tmp_path, monkeypatch):
    folder = setup_directory(tmp_path, monkeypatch)
    _file(folder, raw.CURRENT, CUR); _file(folder, raw.PREVIOUS, OLD)
    h = _handler(); h.do_GET()
    h.send_response.assert_called_once_with(200)
    assert h.wfile.getvalue() == download()
    h.send_header.assert_any_call('Content-Type', 'application/zip')
    h.send_header.assert_any_call('Cache-Control', 'no-store')
    h.send_header.assert_any_call('Content-Disposition', 'attachment; filename="vaillant-ebus-raw-preview.zip"')
    h.connection.settimeout.assert_called_once_with(15)
    # No read for denied, disabled, old header, query selector, or non-GET paths.
    import web_server
    reader = Mock(side_effect=AssertionError('unexpected raw read')); monkeypatch.setattr(web_server, 'capture_archive', reader)
    for bad,status in ((_handler(peer='127.0.0.1'),403),(_handler(headers=_headers('system-users')),403),
                       (_handler(headers=_headers(None)),403),(_handler(enabled=False),404),
                       (_handler(path='/api/v1/raw-capture/download?file=other'),404)):
        bad.do_GET(); bad.send_response.assert_called_once_with(status)
    h = _handler(); h.do_POST(); h.send_response.assert_called_once_with(405)
    reader.assert_not_called()


def test_fake_ingress_refuses_unstable_and_concurrent(tmp_path, monkeypatch):
    setup_directory(tmp_path, monkeypatch)
    h = _handler(); h.do_GET(); h.send_response.assert_called_once_with(409)
    h = _handler(); h.active_exports.acquire(); h.do_GET(); h.send_response.assert_called_once_with(429)


def test_launcher_preflight_stops_before_exec_on_invalid_capture(monkeypatch):
    import run_ebusd as launcher
    settings = Settings.from_mapping({'enable_bus': True, 'raw_capture': True,
                                      'network_device': 'enh:192.0.2.128:9999'})
    monkeypatch.setattr(launcher, 'load_settings', lambda: settings)
    monkeypatch.setattr(launcher.os, 'environ', {'PATH': '/usr/bin', 'EBUSD_TEST': 'fixture'})
    check = Mock(); monkeypatch.setattr(launcher, 'check_decoder_config', check)
    prep = Mock(side_effect=ValueError('fixture storage unavailable')); monkeypatch.setattr(launcher, 'prepare_capture', prep)
    idle = Mock(); monkeypatch.setattr(launcher, 'idle', idle)
    broker = Mock(); monkeypatch.setattr(launcher, 'mqtt_broker', broker)
    execve = Mock(); monkeypatch.setattr(launcher.os, 'execve', execve)
    launcher.main()
    check.assert_called_once_with({'PATH': '/usr/bin'})
    prep.assert_called_once_with(); idle.assert_called_once_with()
    broker.assert_not_called(); execve.assert_not_called()


def test_launcher_enabled_uses_exact_readonly_args_after_guard(monkeypatch):
    import run_ebusd as launcher
    settings = Settings.from_mapping({'enable_bus': True, 'raw_capture': True,
                                      'network_device': 'enh:192.0.2.128:9999'})
    monkeypatch.setattr(launcher, 'load_settings', lambda: settings)
    monkeypatch.setattr(launcher.os, 'environ', {'PATH': '/usr/bin', 'EBUSD_TEST': 'fixture'})
    check = Mock(); monkeypatch.setattr(launcher, 'check_decoder_config', check)
    prep = Mock(); monkeypatch.setattr(launcher, 'prepare_capture', prep)
    mask = Mock(); monkeypatch.setattr(launcher.os, 'umask', mask)
    monkeypatch.setattr(launcher, 'mqtt_broker', lambda: None)
    execve = Mock(); monkeypatch.setattr(launcher.os, 'execve', execve)
    launcher.main()
    check.assert_called_once_with({'PATH': '/usr/bin'}); prep.assert_called_once_with()
    mask.assert_called_once_with(0o077)
    args = launcher.build_args(settings, None)
    execve.assert_called_once_with(args[0], args, {'PATH': '/usr/bin'})


def test_passive_decoder_ingress_preview_and_download(tmp_path, monkeypatch):
    from test_passive_decoder import frame, native, wrap, STATUS01, STATUS02, DATETIME
    folder = setup_directory(tmp_path, monkeypatch)
    current = native(wrap(frame("Status01", STATUS01), frame("Status02", STATUS02),
                          frame("DateTime", DATETIME), frame("Status01", STATUS01)))
    old = native(wrap(frame("Status01", STATUS01)))
    _file(folder, raw.CURRENT, current)
    _file(folder, raw.PREVIOUS, old)
    h = _handler(path="/api/v1/raw-capture/decoded")
    h.do_GET()
    h.send_response.assert_called_once_with(200)
    h.send_header.assert_any_call("Content-Type", "application/json; charset=utf-8")
    h.send_header.assert_any_call("Content-Disposition", 'attachment; filename="vaillant-ebus-decoded-preview.json"')
    h.send_header.assert_any_call("Cache-Control", "no-store")
    data = json.loads(h.wfile.getvalue())
    assert len(data["records"]) == 5
    assert data["summary"]["decoded_families"] == {"Status01Evidence9": 3, "Status02": 1, "DateTime": 1}
    assert data["summary"]["runtime_approved"] is False
    assert data["summary"]["physical_accuracy_verified"] is False
    assert all(r["physical_sample_time"] is None and r["runtime_approved"] is False for r in data["records"])
    assert data["records"][0]["fields"]["legacy_state_code"]["value"] == 1
    assert data["records"][0]["ignored_uninterpreted_tail_bytes"] == 2
    assert "pump" not in data["records"][0]["fields"]
    h = _handler(path="/api/v1/raw-capture/decoded-preview")
    h.do_GET()
    h.send_response.assert_called_once_with(200)
    assert not any(c.args[0] == "Content-Disposition" for c in h.send_header.call_args_list)
    preview = json.loads(h.wfile.getvalue())
    assert len(preview["sample_current_file"]) == 3
    assert all(r["source_native_file"] == raw.CURRENT for r in preview["sample_current_file"])
    assert preview["sample_current_file"][0] == data["records"][3]
    assert preview["summary"] == data["summary"]
    assert (folder / raw.CURRENT).read_bytes() == current
    assert (folder / raw.PREVIOUS).read_bytes() == old


def test_passive_decode_ingress_denies_before_any_file_access(monkeypatch):
    import web_server
    reader = Mock(side_effect=AssertionError("unexpected raw read"))
    monkeypatch.setattr(web_server, "capture_archive", reader)
    for endpoint in ("/api/v1/raw-capture/decoded", "/api/v1/raw-capture/decoded-preview"):
        for bad, status in (
            (_handler(path=endpoint, peer="127.0.0.1"), 403),
            (_handler(path=endpoint, headers=_headers("system-users")), 403),
            (_handler(path=endpoint, headers=_headers(None)), 403),
            (_handler(path=endpoint, enabled=False), 404),
            (_handler(path=endpoint + "?file=other"), 404),
        ):
            bad.do_GET()
            bad.send_response.assert_called_once_with(status)
        h = _handler(path=endpoint)
        h.do_POST()
        h.send_response.assert_called_once_with(405)
        h = _handler(path=endpoint)
        h.active_exports.acquire()
        h.do_GET()
        h.send_response.assert_called_once_with(429)
    reader.assert_not_called()


def test_passive_decode_ingress_fail_closed_on_tx_and_output_bound(tmp_path, monkeypatch):
    import web_server
    from test_passive_decoder import frame, native, wrap, STATUS01
    folder = setup_directory(tmp_path, monkeypatch)
    current = native(wrap(frame("Status01", STATUS01)))
    path = _file(folder, raw.CURRENT, current)
    _file(folder, raw.PREVIOUS, native(b"\xaa", sent=True))
    for endpoint in ("/api/v1/raw-capture/decoded", "/api/v1/raw-capture/decoded-preview"):
        h = _handler(path=endpoint)
        h.do_GET()
        h.send_response.assert_called_once_with(409)
        assert "records" not in json.loads(h.wfile.getvalue())
    (folder / raw.PREVIOUS).unlink()
    monkeypatch.setattr(web_server, "MAX_DECODED_DOWNLOAD_BYTES", 1)
    h = _handler(path="/api/v1/raw-capture/decoded")
    h.do_GET()
    h.send_response.assert_called_once_with(409)
    assert path.read_bytes() == current
    assert (folder / raw.CURRENT).exists()
