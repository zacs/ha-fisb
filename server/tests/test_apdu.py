from __future__ import annotations

import pytest

from fisb_server.decode.apdu import ApduError, parse_apdu_header

from helpers import make_apdu


def test_time_option_0() -> None:
    frame = make_apdu(413, 8, 35, b"payload")
    h = parse_apdu_header(frame)
    assert (h.product_id, h.time_option, h.hour, h.minute, h.month, h.day) == (413, 0, 8, 35, None, None)
    assert h.segment is None
    assert h.payload_offset == 4
    assert frame[h.payload_offset :] == b"payload"
    assert h.hhmm == "08:35"


def test_time_option_2_has_month_and_day() -> None:
    frame = make_apdu(8, 5, 51, b"x", month=8, day=22)
    h = parse_apdu_header(frame)
    assert (h.time_option, h.month, h.day, h.hour, h.minute) == (2, 8, 22, 5, 51)
    assert h.payload_offset == 5


def test_segmented_apdu() -> None:
    # S flag set, time option 2, then product file id 399, length 3, APDU number 1.
    bits = [(0, 3), (8, 11), (1, 1), (2, 2), (8, 4), (22, 5), (5, 5), (51, 6), (399, 10), (3, 9), (1, 9)]
    value = nbits = 0
    for v, n in bits:
        value, nbits = (value << n) | v, nbits + n
    pad = (-nbits) % 8
    frame = (value << pad).to_bytes((nbits + pad) // 8, "big") + b"z"
    h = parse_apdu_header(frame)
    assert h.segment is not None
    assert (h.segment.product_file_id, h.segment.product_file_length, h.segment.apdu_number) == (399, 3, 1)
    assert h.payload_offset == 9
    assert frame[h.payload_offset :] == b"z"


@pytest.mark.parametrize("time_option", [1, 3])
def test_unused_time_options_are_rejected(time_option: int) -> None:
    frame = bytearray(make_apdu(63, 1, 2, b"\x00" * 8))
    frame[1] = (frame[1] & ~0x01) | (time_option >> 1)
    frame[2] = (frame[2] & 0x7F) | ((time_option & 1) << 7)
    with pytest.raises(ApduError, match="time option"):
        parse_apdu_header(bytes(frame))


def test_out_of_range_time_is_rejected() -> None:
    with pytest.raises(ApduError, match="out of range"):
        parse_apdu_header(make_apdu(63, 1, 60, b"\x00" * 4))


def test_truncated_header() -> None:
    with pytest.raises(ApduError, match="truncated"):
        parse_apdu_header(b"\x00\x7f")
