from __future__ import annotations

import pytest

from fisb_server.decode.apdu import parse_apdu_header
from fisb_server.decode.global_block import BlockError, block_bounds, parse_block_header
from fisb_server.decode.products import NEXRAD_CONUS
from fisb_server.decode.uplink import iter_info_frames
from fisb_server.ingest import RawUplink, file_lines, parse_line

from helpers import TG30


def test_header_bits_for_scaled_products() -> None:
    h = parse_block_header(63, bytes([0x83, 0xC8, 0x22]))
    assert (h.run_length, h.southern, h.scale, h.block_number) == (True, False, 0, 247842)
    h = parse_block_header(64, bytes([0x52, 0xBE, 0xA3]))
    assert (h.run_length, h.southern, h.scale, h.block_number) == (False, True, 1, 0x2BEA3)


def test_reserved_scale_is_rejected() -> None:
    with pytest.raises(BlockError):
        parse_block_header(63, bytes([0x30, 0, 0]))


def test_icing_header_carries_altitude_not_scale() -> None:
    h = parse_block_header(70, bytes([0xB0, 0x00, 0x01]))
    assert h.altitude_level == 3
    assert h.scale == 1
    assert not h.southern


def test_high_resolution_bounds() -> None:
    b = block_bounds(247842, 0)  # row 550, column 342: first regional block in tg30
    assert b.north == pytest.approx(36 + 44 / 60)
    assert b.south == pytest.approx(36 + 40 / 60)
    assert b.west == pytest.approx(-86.4)
    assert b.east == pytest.approx(-85.6)


def test_block_zero_is_at_the_equator_and_prime_meridian() -> None:
    b = block_bounds(0, 0)
    assert (b.south, b.west) == (0.0, 0.0)
    assert b.north == pytest.approx(4 / 60)
    assert b.east == pytest.approx(0.8)


def test_medium_scale_extends_south_and_east_from_the_named_cell() -> None:
    b = block_bounds(179875, 1)  # row 399, column 325: first CONUS block in tg30
    assert b.north == pytest.approx(26 + 40 / 60)
    assert b.north - b.south == pytest.approx(20 / 60)
    assert b.west == pytest.approx(-100.0)
    assert b.east - b.west == pytest.approx(4.0)


def test_high_latitude_blocks_are_double_width_and_even() -> None:
    odd = block_bounds(405001, 0)
    even = block_bounds(405000, 0)
    assert odd == even
    assert even.south == pytest.approx(60.0)
    assert even.east - even.west == pytest.approx(1.6)


def test_seattle_cell() -> None:
    # The high-resolution block holding 47.61 N, 122.33 W.
    row = int(47.61 * 60 / 4)
    col = int((360 - 122.33) * 60 / 48)
    b = block_bounds(row * 450 + col, 0)
    assert b.south <= 47.61 < b.north
    assert b.west <= -122.33 < b.east


def test_conus_blocks_sit_on_a_five_block_lattice() -> None:
    """Every scale-1 block number in the capture is a multiple-of-5 column in a row = 4 mod 5.

    This is the evidence for stepping empty-block bitmaps by 5 at medium scale
    (docs/fisb-notes.md).
    """
    seen = 0
    for line in file_lines([TG30]):
        up = parse_line(line)
        if not isinstance(up, RawUplink):
            continue
        for frame in iter_info_frames(up.payload):
            if frame.frame_type != 0:
                continue
            apdu = parse_apdu_header(frame.data)
            if apdu.product_id != NEXRAD_CONUS:
                continue
            h = parse_block_header(apdu.product_id, frame.data[apdu.payload_offset :])
            row, col = divmod(h.block_number, 450)
            assert (h.scale, row % 5, col % 5) == (1, 4, 0)
            seen += 1
    assert seen == 1087
