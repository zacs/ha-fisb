"""Test helpers: fixture paths and builders for synthetic uplinks."""

from __future__ import annotations

import socket
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
TG30 = FIXTURES / "tg30-uplinks.txt.gz"
FA_SAMPLE = FIXTURES / "fa-sample-uplinks.txt.gz"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_uplink(
    frames: list[tuple[int, bytes]] = (),
    *,
    lat: float = 47.5,
    lon: float = -122.3,
    site: int = 6,
    app_data_valid: bool = True,
) -> bytes:
    """Build a 432-byte ground uplink with the given (frame type, data) information frames."""
    raw_lat = round((lat % 180.0) / 360.0 * (1 << 24)) & 0x7FFFFF
    raw_lon = round((lon % 360.0) / 360.0 * (1 << 24)) & 0xFFFFFF
    header = bytearray(8)
    header[0] = raw_lat >> 15
    header[1] = (raw_lat >> 7) & 0xFF
    header[2] = ((raw_lat & 0x7F) << 1) | (raw_lon >> 23)
    header[3] = (raw_lon >> 15) & 0xFF
    header[4] = (raw_lon >> 7) & 0xFF
    header[5] = ((raw_lon & 0x7F) << 1) | 1
    header[6] = 0x80 | (0x20 if app_data_valid else 0) | 3
    header[7] = site << 4
    body = bytearray()
    for frame_type, data in frames:
        body += bytes([len(data) >> 1, ((len(data) & 1) << 7) | frame_type]) + data
    payload = bytes(header) + bytes(body)
    assert len(payload) <= 432, "frames too long for one uplink"
    return payload + bytes(432 - len(payload))


def make_apdu(
    product_id: int, hour: int, minute: int, payload: bytes, *, month: int | None = None, day: int | None = None
) -> bytes:
    """Build an APDU (time option 0, or 2 when month/day are given) without segmentation."""
    bits = [(0, 3), (product_id, 11), (0, 1)]
    if month is None:
        bits.append((0, 2))
    else:
        bits += [(2, 2), (month, 4), (day or 0, 5)]
    bits += [(hour, 5), (minute, 6)]
    value = 0
    nbits = 0
    for v, n in bits:
        value = (value << n) | v
        nbits += n
    pad = (-nbits) % 8
    value <<= pad
    return value.to_bytes((nbits + pad) // 8, "big") + payload


def uplink_line(payload: bytes, **fields: object) -> str:
    trailer = "".join(f"{k}={v};" for k, v in fields.items())
    return f"+{payload.hex()};{trailer}\n"
