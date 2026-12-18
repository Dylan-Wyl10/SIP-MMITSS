"""Read BSM MessageFrames from PCAP/PCAPNG captures or text files.

PCAP: classic pcap and pcapng. Known link, IPv4/IPv6 and UDP headers are skipped first
(Ethernet, Linux cooked v1/v2, raw IP); the rest of the packet is searched for `0014`. A
candidate is accepted when its UPER length fits inside the packet and it decodes as a
complete, in-range BSM, so BSMs inside UDP, WSMP/IEEE 1609.2 or vendor wrappers are found
and trailing signatures are dropped. Other J2735 messages (MAP, SPaT, ...) are skipped whole.
Text: every hex token starting with `0014` whose length field matches is taken (plain
hex-per-line files, CSV columns, logs). With `time_column`, the file is read as CSV and
that column is used as the timestamp (epoch seconds or milliseconds).
"""

import csv
import re
import struct
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from .j2735_bsm import BSM_MESSAGE_ID, decode_bsm, frame_length

PCAP_MAGICS = {b"\xd4\xc3\xb2\xa1": ("<", 1e-6), b"\xa1\xb2\xc3\xd4": (">", 1e-6),
               b"\x4d\x3c\xb2\xa1": ("<", 1e-9), b"\xa1\xb2\x3c\x4d": (">", 1e-9)}
PCAPNG_SHB = b"\x0a\x0d\x0d\x0a"
# MessageFrame starts: BSM (20) and the other J2735 messages large enough to hold a decoy BSM header:
# MAP (18), SPaT (19), RTCM (28), SRM (29), SSM (30), TIM (31).
FRAME_START = re.compile(rb"\x00[\x12\x13\x14\x1c\x1d\x1e\x1f]")
HEX_TOKEN = re.compile(r"(?<![0-9A-Fa-f])0014[0-9A-Fa-f]{6,}(?![0-9A-Fa-f])")


class Record(dict):
    """One BSM occurrence: source, index, timestamp (s or None), raw bytes."""


def _plausible(frame: bytes) -> bool:
    try:
        b = decode_bsm(frame)
    except ValueError:
        return False
    return b["sec_mark"] <= 60999 or b["sec_mark"] == 65535  # 61000..65534 are reserved


def _any_frame_length(data: bytes, offset: int) -> Optional[int]:
    """Like frame_length, for any J2735 MessageFrame (any messageId)."""
    return frame_length(BSM_MESSAGE_ID + data[offset + 2:offset + 4])


def _payload_offset(packet: bytes, linktype: int) -> int:
    """Offset past link, IP and UDP headers when they are recognised; 0 otherwise."""
    proto, off = None, 0
    if linktype == 1 and len(packet) >= 14:  # Ethernet (optionally one VLAN tag)
        proto, off = int.from_bytes(packet[12:14], "big"), 14
        if proto == 0x8100 and len(packet) >= 18:
            proto, off = int.from_bytes(packet[16:18], "big"), 18
    elif linktype == 113 and len(packet) >= 16:  # Linux cooked capture v1
        proto, off = int.from_bytes(packet[14:16], "big"), 16
    elif linktype == 276 and len(packet) >= 20:  # Linux cooked capture v2
        proto, off = int.from_bytes(packet[0:2], "big"), 20
    elif linktype in (101, 12, 14, 228, 229) and packet:  # raw IP (or bare payload)
        version = packet[0] >> 4
        proto = 0x0800 if version == 4 else 0x86DD if version == 6 else None
    if proto == 0x0800 and len(packet) >= off + 20 and packet[off + 9] == 17:
        off += (packet[off] & 0x0F) * 4 + 8
    elif proto == 0x86DD and len(packet) >= off + 48 and packet[off + 6] == 17:
        off += 40 + 8
    return off if off < len(packet) else 0


def _first_frame(packet: bytes, linktype: int) -> Optional[bytes]:
    """First valid BSM in the packet. Other J2735 messages that fit in the packet (MAP, SPaT,
    ...) are skipped whole, so byte runs inside them that look like a BSM are never taken."""
    start = _payload_offset(packet, linktype)
    while True:
        m = FRAME_START.search(packet, start)
        if not m:
            return None
        off = m.start()
        n = _any_frame_length(packet, off)
        if n and off + n <= len(packet):
            if packet[off + 1] != BSM_MESSAGE_ID[1]:
                start = off + n
                continue
            if _plausible(packet[off:off + n]):
                return packet[off:off + n]
        start = off + 1


def _classic_packets(data: bytes) -> Iterator[Tuple[float, int, bytes]]:
    endian, res = PCAP_MAGICS[data[:4]]
    if len(data) < 24:
        return  # header only
    linktype = struct.unpack(endian + "I", data[20:24])[0] & 0xFFFF
    pos = 24
    while pos + 16 <= len(data):
        sec, frac, incl, _ = struct.unpack(endian + "IIII", data[pos:pos + 16])
        pos += 16
        if pos + incl > len(data):
            return  # truncated final packet
        yield sec + frac * res, linktype, data[pos:pos + incl]
        pos += incl


def _pcapng_packets(data: bytes) -> Iterator[Tuple[Optional[float], int, bytes]]:
    pos, endian, resolutions, linktypes = 0, "<", [], []
    while pos + 12 <= len(data):
        btype = data[pos:pos + 4]
        if btype == PCAPNG_SHB:
            endian = "<" if data[pos + 8:pos + 12] == b"\x4d\x3c\x2b\x1a" else ">"
            resolutions, linktypes = [], []
        blen = struct.unpack(endian + "I", data[pos + 4:pos + 8])[0]
        if blen < 12 or pos + blen > len(data):
            return
        btype = struct.unpack(endian + "I", data[pos:pos + 4])[0]
        body = data[pos + 8:pos + blen - 4]
        if btype == 1 and len(body) >= 8:  # Interface Description Block: link type, then if_tsresol (option 9)
            linktypes.append(struct.unpack(endian + "H", body[0:2])[0])
            res, opt = 1e-6, 8
            while opt + 4 <= len(body):
                code, olen = struct.unpack(endian + "HH", body[opt:opt + 4])
                if code == 0:
                    break
                if code == 9 and olen >= 1:
                    v = body[opt + 4]
                    res = 2.0 ** -(v & 0x7F) if v & 0x80 else 10.0 ** -v
                opt += 4 + ((olen + 3) & ~3)
            resolutions.append(res)
        elif btype == 6 and len(body) >= 20:  # Enhanced Packet Block
            iface, hi, lo, cap = struct.unpack(endian + "IIII", body[:16])
            res = resolutions[iface] if iface < len(resolutions) else 1e-6
            yield ((hi << 32) | lo) * res, linktypes[iface] if iface < len(linktypes) else 1, body[20:20 + cap]
        elif btype == 3 and len(body) >= 4:  # Simple Packet Block (no timestamp)
            yield None, linktypes[0] if linktypes else 1, body[4:]
        pos += blen


def read_pcap(path: Path) -> List[Record]:
    data = Path(path).read_bytes()
    if data[:4] in PCAP_MAGICS:
        packets = _classic_packets(data)
    elif data[:4] == PCAPNG_SHB:
        packets = _pcapng_packets(data)
    else:
        raise ValueError("not a pcap/pcapng file")
    out = []
    for i, (ts, linktype, pkt) in enumerate(packets, start=1):
        frame = _first_frame(pkt, linktype)
        if frame:
            out.append(Record(source=str(path), index=i, timestamp=ts, raw=frame))
    return out


def _token_frames(text: str) -> Iterator[bytes]:
    for tok in HEX_TOKEN.findall(text):
        if len(tok) % 2:
            continue
        raw = bytes.fromhex(tok)
        if frame_length(raw) == len(raw) and _plausible(raw):
            yield raw


def _parse_time(value: str) -> Optional[float]:
    try:
        t = float(value)
    except (TypeError, ValueError):
        return None
    return t / 1000.0 if t > 1e11 else t  # epoch ms -> s


def read_text(path: Path, time_column: Optional[str] = None) -> List[Record]:
    out = []
    with open(path, newline="", encoding="utf-8", errors="replace") as fh:
        if time_column:
            reader = csv.DictReader(fh)
            if time_column not in (reader.fieldnames or []):
                raise ValueError(f"no column named '{time_column}' in the CSV header")
            for i, row in enumerate(reader, start=1):
                for raw in _token_frames(" ".join(v for v in row.values() if isinstance(v, str))):
                    out.append(Record(source=str(path), index=i, timestamp=_parse_time(row[time_column]), raw=raw))
        else:
            for i, line in enumerate(fh, start=1):
                for raw in _token_frames(line):
                    out.append(Record(source=str(path), index=i, timestamp=None, raw=raw))
    return out


def read_any(path: Path, time_column: Optional[str] = None) -> List[Record]:
    with open(path, "rb") as fh:
        head = fh.read(4)
    if head in PCAP_MAGICS or head == PCAPNG_SHB:
        return read_pcap(path)
    return read_text(path, time_column)
