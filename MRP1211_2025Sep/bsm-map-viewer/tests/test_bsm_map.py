"""Run with:  python3 -m unittest discover -s tests"""

import struct
import tempfile
import unittest
from pathlib import Path

from bsm_map.cli import file_labels, main
from bsm_map.j2735_bsm import decode_bsm
from bsm_map.readers import _first_frame, read_any

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "synthetic_warren_northbound.txt"
# Expected values below were produced by the MMITSS AsnJ2735Lib decoder.
BSM_UNAVAILABLE = "00142F40723071BE6059276FBE149CE4E07600007FFFFFFFFFFFF080FDFA1FA1007FFF8000000001040D0000002034001400"
BSM_WITH_MOTION = "00142F42B23071BE796D6771EDB69CE3ABC680007FFFFFFFF22F68A5FDFA1FA1007FFF8000000001040D0000002034001400"
# Byte runs from real captures that start with 0014 and a fitting length but are not BSMs (AsnJ2735Lib rejects
# them): one inside a SPaT from an MMITSS VSP log, one inside a signed MAP from a Danlaw OBU log.
NOT_BSM = [
    "00143f002021c00000a2d401810f000004ecc4eea01008d80000272f273e009043c0000137e937e806821e000009bf49bf40"
    "3810f00000516a516a01e08780000276",
    "001450570bf9e8a1488900032406000186045480000080001501e3bb835b0ef952f3997b1ad1f4e95004f79609320000004000"
    "2a13a58006ae5e42a5e5b2f5b5a3e1d29c09e814809000424220002060044800",
]


def ipv6_udp_packet(payload: bytes) -> bytes:
    # Ethernet with a source MAC containing 00 14 32 (a decoy "BSM" header), IPv6, UDP.
    eth = b"\xff" * 6 + b"\x00\x14\x32\x52\xa4\x93" + b"\x86\xdd"
    ip6 = struct.pack(">IHBB", 0x60000000, 8 + len(payload), 17, 1) + b"\x00" * 32
    udp = struct.pack(">HHHH", 2700, 35850, 8 + len(payload), 0)
    return eth + ip6 + udp + payload


class DecodeTest(unittest.TestCase):
    def test_unavailable_fields(self):
        b = decode_bsm(bytes.fromhex(BSM_UNAVAILABLE))
        self.assertEqual((b["msg_count"], b["temp_id"], b["sec_mark"]), (1, 3368142585, 33124))
        self.assertAlmostEqual(b["lat"], 42.3269161, places=7)
        self.assertAlmostEqual(b["lon"], -83.0476563, places=7)
        self.assertIsNone(b["speed_mps"])
        self.assertIsNone(b["heading_deg"])
        self.assertIsNone(b["elevation_m"])

    def test_speed_heading(self):
        b = decode_bsm(bytes.fromhex(BSM_WITH_MOTION))
        self.assertEqual((b["msg_count"], b["sec_mark"]), (10, 58805))
        self.assertAlmostEqual(b["lat"], 42.3555693, places=7)
        self.assertAlmostEqual(b["speed_mps"], 22.36, places=2)
        self.assertAlmostEqual(b["heading_deg"], 334.8625, places=3)

    def test_rejects_non_bsm(self):
        with self.assertRaises(ValueError):
            decode_bsm(bytes.fromhex("001400"))
        for h in NOT_BSM:
            with self.assertRaises(ValueError, msg=h):
                decode_bsm(bytes.fromhex(h))

    def test_rejects_wrong_length_and_out_of_range(self):
        raw = bytearray.fromhex(BSM_WITH_MOTION)
        longer = bytes([0x00, 0x14, raw[2] + 1]) + bytes(raw[3:]) + b"\x00"  # contents end one octet early
        with self.assertRaises(ValueError):
            decode_bsm(longer)
        raw[3 + 23] |= 0x7F  # heading is bits 185..199 of the body: set it to 32767 (> 28800)
        raw[3 + 24] = 0xFF
        with self.assertRaisesRegex(ValueError, "heading"):
            decode_bsm(bytes(raw))


class ReaderTest(unittest.TestCase):
    def test_hex_text(self):
        self.assertEqual(len(read_any(EXAMPLE)), 137)

    def test_pcap_and_pcapng(self):
        bsm = bytes.fromhex(BSM_WITH_MOTION)
        pkt = ipv6_udp_packet(b"\x01\x03\x00\x20\x38\x03\x80\x35" + bsm + b"\xde\xad")  # vendor wrapper + trailer
        with tempfile.TemporaryDirectory() as d:
            pcap = Path(d) / "x.pcap"
            pcap.write_bytes(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
                             + struct.pack("<IIII", 1790615458, 805000, len(pkt), len(pkt)) + pkt)
            ng = Path(d) / "x.pcapng"
            shb = struct.pack("<IIIHHq", 0x0A0D0D0A, 28, 0x1A2B3C4D, 1, 0, -1) + struct.pack("<I", 28)
            idb = struct.pack("<IIHHI", 1, 20, 1, 0, 65535) + struct.pack("<I", 20)
            ts = 1790615458805000
            body = struct.pack("<IIIII", 0, ts >> 32, ts & 0xFFFFFFFF, len(pkt), len(pkt)) + pkt + b"\x00" * (-len(pkt) % 4)
            epb = struct.pack("<II", 6, 12 + len(body)) + body + struct.pack("<I", 12 + len(body))
            ng.write_bytes(shb + idb + epb)
            for path in (pcap, ng):
                recs = read_any(path)
                self.assertEqual(len(recs), 1, path)
                self.assertEqual(recs[0]["raw"], bsm)
                self.assertAlmostEqual(recs[0]["timestamp"], 1790615458.805, places=3)


    def test_skips_bsm_lookalikes_inside_other_messages(self):
        bsm = bytes.fromhex(BSM_WITH_MOTION)
        spat = b"\x00\x13" + bytes([len(bsm) + 2]) + b"\x01\x02" + bsm  # a "BSM" inside a SPaT is not a BSM
        self.assertIsNone(_first_frame(spat, 147))
        self.assertEqual(_first_frame(spat + bsm, 147), bsm)

    def test_csv_with_time_column(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "export.csv"
            path.write_text("send_time_ms,payload\n1790615458805," + BSM_WITH_MOTION + "\n")
            recs = read_any(path, "send_time_ms")
            self.assertEqual(len(recs), 1)
            self.assertAlmostEqual(recs[0]["timestamp"], 1790615458.805, places=3)


class CliTest(unittest.TestCase):
    def test_same_file_names_get_unique_labels(self):
        labels = file_labels([Path("a/run1/rxa.pcap"), Path("a/run2/rxa.pcap"), Path("b/drive.txt")])
        self.assertEqual(sorted(labels.values()), ["drive.txt", "run1/rxa.pcap", "run2/rxa.pcap"])

    def test_bad_arguments_fail_cleanly(self):
        with tempfile.TemporaryDirectory() as d:
            out = str(Path(d) / "m.html")
            self.assertEqual(main([str(EXAMPLE), "-o", out, "--marker", "no-coordinates"]), 2)
            self.assertEqual(main([str(Path(d) / "missing.pcap"), "-o", out]), 2)
            self.assertEqual(main([str(EXAMPLE), "-o", out, "--time-column", "nope"]), 2)

    def test_map_and_csv(self):
        with tempfile.TemporaryDirectory() as d:
            out, csv_out = Path(d) / "m.html", Path(d) / "m.csv"
            self.assertEqual(main([str(EXAMPLE), "-o", str(out), "--csv", str(csv_out), "--marker", "Warren=42.3566446,-83.0644235"]), 0)
            self.assertIn("World_Imagery", out.read_text())
            self.assertEqual(len(csv_out.read_text().strip().splitlines()), 138)


if __name__ == "__main__":
    unittest.main()
