"""Synthetic file/byte fixtures only; never opens real capture or a socket."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_STORED, ZIP_DEFLATED

from vaillant_control import passive_decoder as d

# Synthetic, deliberately includes escaped data and unavailable sensor sentinels.
STATUS01 = bytes([0xa9,0xaa,0,0x80,255,42,1,0x33,0x44])
STATUS02 = bytes([2,55,0xa9,70,0xaa])
DATETIME = bytes([1,0x56,0x34,0x12,0xff,0xff,0xff,0xff,0,0x80])


def escaped(data):
    out=bytearray()
    for x in data:
        if x in (0xa9,0xaa):
            out.extend((0xa9,x-0xa9))
        else:
            out.append(x)
    return bytes(out)


def frame(family, response, *, corrupt_response=False, corrupt_command=False, ack=True):
    pb,sb,identifier={"Status01":(0xb5,0x11,1),"Status02":(0xb5,0x11,2),
                       "DateTime":(0xb5,0x04,0),"Unknown":(0xb5,0x11,3)}[family]
    cmd=escaped(bytes([0x10,8,pb,sb,1,identifier]))
    rsp=escaped(bytes([len(response)])+response)
    c_crc=escaped(bytes([d.crc_wire(cmd)^int(corrupt_command)]))
    r_crc=escaped(bytes([d.crc_wire(rsp)^int(corrupt_response)]))
    return cmd+c_crc+b"\x00"+rsp+r_crc+(b"\x00" if ack else b"")


def native(wire, sent=False):
    direction=">" if sent else "<"
    return b"".join(f"2026-01-02 12:34:56.789 {direction}{x:02x} \n".encode() for x in wire)


def archive(files, *, change=None, extras=(), compression=ZIP_STORED):
    manifest={"schema_version":1,"producer_commit":d.PIN,"files":[
        {"file":name,"sha256":sha256(data).hexdigest(),"bytes":len(data),
         "received_symbol_records":data.count(b" <"),"sent_symbol_records":data.count(b" >")}
        for name,data in files]}
    if change:
        change(manifest)
    out=BytesIO()
    with ZipFile(out,"w",compression=compression) as z:
        for name,data in [*files, *extras]:
            z.writestr(name,data)
        z.writestr("manifest.json",json.dumps(manifest))
    return out.getvalue()


def wrap(*segments):
    return b"\xaa"+b"\xaa".join(segments)+b"\xaa"


class OfflineEvidenceTests(unittest.TestCase):
    def test_pinned_crc_table_head_tail(self):
        self.assertEqual(d.TABLE[:8],(0,0x9b,0xad,0x36,0xc1,0x5a,0x6c,0xf7))
        self.assertEqual(d.TABLE[-4:],(0x4d,0xd6,0xe0,0x7b))

    def test_three_exact_widths_and_escaped_wire_crc(self):
        blob=archive([(d.NAMES[0],native(wrap(frame("Status01",STATUS01),
                                              frame("Status02",STATUS02),
                                              frame("DateTime",DATETIME))))])
        summary,rows=d.analyze(blob,collect_records=True)
        self.assertEqual(summary["counts"]["master_crc_valid"],3)
        self.assertEqual(summary["counts"]["master_slave_complete"],3)
        self.assertEqual(summary["decoded_families"],{"Status01Evidence9":1,"Status02":1,"DateTime":1})
        self.assertEqual(rows[0]["fields"]["flow_historical_c"]["value"],84.5)
        self.assertEqual(rows[0]["fields"]["return_historical_c"]["value"],85)
        self.assertIsNone(rows[0]["fields"]["outside_historical_c"]["value"])
        self.assertIsNone(rows[0]["fields"]["dhw_historical_c"]["value"])
        self.assertEqual(rows[0]["fields"]["legacy_state_code"]["value"],1)
        self.assertEqual(rows[0]["ignored_uninterpreted_tail_bytes"],2)
        self.assertEqual(rows[1]["fields"]["current_1_documented_c"]["value"],84.5)
        self.assertEqual(rows[2]["fields"]["clock_documented"]["value"],"12:34:56")
        self.assertIsNone(rows[2]["fields"]["date_documented"]["value"])
        self.assertIsNone(rows[2]["fields"]["temperature_documented_c"]["value"])
        self.assertTrue(all(not row["runtime_approved"] and row["physical_sample_time"] is None for row in rows))
        self.assertEqual(rows[0]["source_archive_sha256"],sha256(blob).hexdigest())
        self.assertEqual(d.analyze(blob)[1],[])

    def test_refuse_crc_ack_width_unknown_and_escape(self):
        blob=archive([(d.NAMES[0],native(wrap(
            frame("Status01",STATUS01,corrupt_command=True),
            frame("Status01",STATUS01,corrupt_response=True),
            frame("Status01",STATUS01,ack=False),
            frame("Status01",STATUS01[:-2]),
            frame("Status02",STATUS02+b"\x01"),
            frame("Unknown",STATUS01),
            b"\xa9\xfe",
            frame("Status01",STATUS01)+b"\x00")))])
        summary,rows=d.analyze(blob,collect_records=True)
        self.assertEqual(rows,[])
        c=summary["counts"]
        for reason in ("command_crc_invalid","response_crc_invalid","missing_response_ack","escape_error","response_trailing"):
            self.assertEqual(c[reason],1)
        self.assertEqual(summary["decoded_families"],{"Status01Evidence9:refused_width":1,"Status02:refused_width":1})
        self.assertEqual(c["master_slave_complete"],3)

    def test_no_cross_rotation_or_edge_reconstruction(self):
        f=frame("Status01",STATUS01)
        cut=len(f)//2
        old=native(b"\xaa"+f[:cut])
        now=native(f[cut:]+b"\xaa")
        s,rows=d.analyze(archive([(d.NAMES[0],now),(d.NAMES[1],old)]),collect_records=True)
        self.assertEqual(rows,[])
        self.assertEqual(s["counts"]["files"],2)
        self.assertEqual(s["counts"]["pre_sync_symbols"],len(f)-cut)
        self.assertEqual(s["counts"]["post_last_sync_symbols"],cut)

    def test_archive_refuses_untrusted_manifest_files_and_directions(self):
        data=native(wrap(frame("Status01",STATUS01)))
        cases=[
            archive([(d.NAMES[0],data)],extras=[("../leak",b"x")]),
            archive([(d.NAMES[1],data)]),
            archive([(d.NAMES[0],data)],compression=ZIP_DEFLATED),
            archive([(d.NAMES[0],data)],change=lambda m:m.update(producer_commit="wrong")),
            archive([(d.NAMES[0],data)],change=lambda m:m["files"][0].update(sha256="0"*64)),
            archive([(d.NAMES[0],data)],change=lambda m:m["files"][0].update(received_symbol_records=0)),
            archive([(d.NAMES[0],data[:-1])]),
            archive([(d.NAMES[0],native(b"\xaa",sent=True))]),
        ]
        for blob in cases:
            with self.subTest(),self.assertRaises(d.Refused):
                d.analyze(blob)
        with patch.object(d,"ZIP_LIMIT",4),self.assertRaises(d.Refused):
            d.analyze(b"not-a-zip")

    def test_invalid_sensor_fields_are_null_and_not_physical_truth(self):
        bad=bytes([0xfe,255,0,0x80,0xfe,255,255,0x99,0x99])
        blob=archive([(d.NAMES[0],native(wrap(frame("Status01",bad))))])
        _,rows=d.analyze(blob,collect_records=True)
        self.assertEqual(rows[0]["fields"]["flow_historical_c"],{"value":None,"quality":"invalid_type"})
        self.assertEqual(rows[0]["fields"]["legacy_state_code"],{"value":None,"quality":"unavailable"})
        self.assertFalse(rows[0]["physical_accuracy_verified"])

    def test_exclusive_private_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"output.jsonl"
            d.write_jsonl(path,[{"synthetic":True}])
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            with self.assertRaises(FileExistsError):
                d.write_jsonl(path,[{"overwriting":True}])
            self.assertEqual(json.loads(path.read_text()),{"synthetic":True})


if __name__=="__main__":
    unittest.main()
