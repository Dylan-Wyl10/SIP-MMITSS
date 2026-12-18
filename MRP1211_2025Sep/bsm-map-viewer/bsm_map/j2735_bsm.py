"""Decode SAE J2735 BSM MessageFrames (UPER) using only the Python standard library.

BSMcoreData is a fixed-width SEQUENCE, so every core field sits at a fixed bit offset
right after the BasicSafetyMessage preamble. That lets us read position, speed, heading,
etc. without an ASN.1 compiler. Part II, regional extensions and extension additions are
not decoded, but their UPER framing (counts and open-type lengths) is walked so that the
message must end exactly where its length field says. Together with the J2735 value-range
checks this rejects byte runs that merely look like a BSM header (e.g. inside MAP or SPaT).
"""

from typing import Optional

BSM_MESSAGE_ID = b"\x00\x14"  # MessageFrame extension bit 0 + messageId 20

# BasicSafetyMessage preamble (extension bit, partII present, regional present) then BSMcoreData.
_FIELDS = [
    ("ext", 1), ("part_ii", 1), ("regional", 1),
    ("msg_count", 7), ("temp_id", 32), ("sec_mark", 16),
    ("lat", 31), ("lon", 32), ("elev", 16),
    ("semi_major", 8), ("semi_minor", 8), ("orientation", 16),
    ("transmission", 3), ("speed", 13), ("heading", 15), ("angle", 8),
    ("accel_long", 12), ("accel_lat", 12), ("accel_vert", 8), ("yaw_rate", 16),
    ("wheel_brakes", 5), ("traction", 2), ("abs", 2), ("scs", 2), ("brake_boost", 2), ("aux_brakes", 2),
    ("width", 10), ("length", 12),
]
_CORE_BITS = sum(w for _, w in _FIELDS)

# Largest valid raw (offset) value for fields whose constraint does not fill their bit width.
_MAX_RAW = {
    "lat": 1800000001,      # Latitude -900000000..900000001
    "lon": 3600000000,      # Longitude -1799999999..1800000001
    "heading": 28800,       # Heading 0..28800
    "angle": 253,           # SteeringWheelAngle -126..127
    "accel_long": 4001,     # Acceleration -2000..2001
    "accel_lat": 4001,
    "accel_vert": 254,      # VerticalAcceleration -127..127
    "yaw_rate": 65534,      # YawRate -32767..32767
    "brake_boost": 2,       # BrakeBoostApplied {unavailable, off, on}
}


def frame_length(data: bytes, offset: int = 0) -> Optional[int]:
    """Total MessageFrame length in bytes starting at `offset`, from its UPER length field."""
    if len(data) < offset + 3 or data[offset:offset + 2] != BSM_MESSAGE_ID:
        return None
    first = data[offset + 2]
    if first < 0x80:
        return 3 + first
    if first < 0xC0 and len(data) > offset + 3:
        return 4 + (((first & 0x3F) << 8) | data[offset + 3])
    return None


class _Bits:
    """Big-endian bit reader over a bytes object."""

    def __init__(self, data: bytes):
        self.value, self.total, self.pos = int.from_bytes(data, "big"), len(data) * 8, 0

    def read(self, width: int) -> int:
        if self.pos + width > self.total:
            raise ValueError("BSM ends before its contents do")
        self.pos += width
        return (self.value >> (self.total - self.pos)) & ((1 << width) - 1)

    def skip_open_type(self) -> None:
        first = self.read(8)
        if first < 0x80:
            n = first
        elif first < 0xC0:
            n = ((first & 0x3F) << 8) | self.read(8)
        else:
            raise ValueError("fragmented open type")
        if n == 0:
            raise ValueError("empty open type")
        self.read(8 * n)


def _check_tail(bits: _Bits, f: dict) -> None:
    """Walk partII, regional and extension additions; the encoding must then end at the last octet."""
    if f["part_ii"]:  # SEQUENCE (SIZE(1..8)) OF PartIIcontent {partII-Id (0..63), partII-Value}
        for _ in range(bits.read(3) + 1):
            bits.read(6)
            bits.skip_open_type()
    if f["regional"]:  # SEQUENCE (SIZE(1..4)) OF RegionalExtension {regionId (0..255), regExtValue}
        for _ in range(bits.read(2) + 1):
            bits.read(8)
            bits.skip_open_type()
    if f["ext"]:  # extension additions: count (normally small number), presence bitmap, open types
        if bits.read(1):
            raise ValueError("too many extension additions")
        present = bits.read(bits.read(6) + 1)
        for _ in range(bin(present).count("1")):
            bits.skip_open_type()
    padding = bits.total - bits.pos
    if padding >= 8 or bits.read(padding):
        raise ValueError("BSM length does not match its contents")


def decode_bsm(raw: bytes) -> dict:
    """Decode one BSM MessageFrame. Unavailable values are returned as None.

    Raises ValueError if `raw` is not exactly one valid BSM MessageFrame.
    """
    n = frame_length(raw)
    if n is None:
        raise ValueError("not a J2735 BSM MessageFrame (must start with 0014 and a valid length)")
    if n != len(raw):
        raise ValueError(f"length field says {n} bytes, got {len(raw)}")
    body = raw[4 if raw[2] & 0x80 else 3:]
    if len(body) * 8 < _CORE_BITS:
        raise ValueError("message too short for BSMcoreData")
    bits, f = _Bits(body), {}
    for name, width in _FIELDS:
        f[name] = bits.read(width)
    for name, limit in _MAX_RAW.items():
        if f[name] > limit:
            raise ValueError(f"{name} out of J2735 range")
    _check_tail(bits, f)

    def scaled(raw_value, unavailable, scale, digits, offset=0):
        return None if raw_value == unavailable else round((raw_value + offset) * scale, digits)

    lat = f["lat"] - 900000000
    lon = f["lon"] - 1799999999
    return {
        "msg_count": f["msg_count"],
        "temp_id": f["temp_id"],
        "sec_mark": f["sec_mark"],  # milliseconds within the minute; 65535 = unavailable
        "lat": None if lat == 900000001 else lat / 1e7,
        "lon": None if lon == 1800000001 else lon / 1e7,
        "elevation_m": scaled(f["elev"], 0, 0.1, 1, -4096),  # raw 0 = -409.6 m = unavailable
        "speed_mps": scaled(f["speed"], 8191, 0.02, 2),
        "heading_deg": scaled(f["heading"], 28800, 0.0125, 4),
        "accuracy_semi_major_m": scaled(f["semi_major"], 255, 0.05, 2),
        "transmission": f["transmission"],
        "width_cm": f["width"],
        "length_cm": f["length"],
        "part_ii": bool(f["part_ii"]),
        "bytes": len(raw),
    }
