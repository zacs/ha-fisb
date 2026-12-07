from __future__ import annotations

import pytest

from fisb_server.decode.uplink import (
    FRAME_TYPE_APDU,
    FRAME_TYPE_SERVICE_STATUS,
    UplinkError,
    iter_info_frames,
    parse_header,
    scrub_service_status,
)
from fisb_server.ingest import RawUplink, file_lines, parse_line

from helpers import TG30, make_uplink


def _first_fixture_uplink() -> RawUplink:
    for line in file_lines([TG30]):
        parsed = parse_line(line)
        if isinstance(parsed, RawUplink):
            return parsed
    raise AssertionError("no uplink in fixture")


def test_header_of_real_uplink() -> None:
    header = parse_header(_first_fixture_uplink().payload)
    assert header.latitude == pytest.approx(40.0383, abs=1e-4)
    assert header.longitude == pytest.approx(-86.2556, abs=1e-4)
    # Ground stations send the position-valid bit clear although the position is right (true of
    # every uplink in both captures; dump978's decoder notes the same). Nothing may depend on it.
    assert not header.position_valid
    assert header.app_data_valid
    assert header.tisb_site_id == 12
    assert header.expected_rate == 3
    assert header.tier_guess == "medium"


@pytest.mark.parametrize(("lat", "lon"), [(47.45, -122.31), (-33.9, 151.2), (0.0, 0.0), (64.8, -147.9)])
def test_header_position_round_trip(lat: float, lon: float) -> None:
    header = parse_header(make_uplink(lat=lat, lon=lon))
    assert header.latitude == pytest.approx(lat, abs=1e-4)
    assert header.longitude == pytest.approx(lon, abs=1e-4)


@pytest.mark.parametrize(
    ("site", "rate", "tier"), [(0, 1, "surface"), (5, 2, "low"), (10, 3, "medium"), (15, 4, "high")]
)
def test_expected_rate_by_site(site: int, rate: int, tier: str) -> None:
    header = parse_header(make_uplink(site=site))
    assert (header.expected_rate, header.tier_guess) == (rate, tier)


def test_wrong_length_is_rejected() -> None:
    with pytest.raises(UplinkError):
        parse_header(bytes(431))


def test_frames_in_order() -> None:
    payload = make_uplink([(FRAME_TYPE_APDU, b"\x01\x02\x03"), (14, b"\xaa" * 5), (FRAME_TYPE_APDU, b"\x09" * 300)])
    frames = list(iter_info_frames(payload))
    assert [(f.frame_type, f.data) for f in frames] == [
        (FRAME_TYPE_APDU, b"\x01\x02\x03"),
        (14, b"\xaa" * 5),
        (FRAME_TYPE_APDU, b"\x09" * 300),
    ]
    assert frames[0].offset == 10


def test_no_frames_when_app_data_invalid() -> None:
    payload = make_uplink([(FRAME_TYPE_APDU, b"\x01\x02\x03")], app_data_valid=False)
    assert list(iter_info_frames(payload)) == []


def test_overrunning_frame_raises_with_offset() -> None:
    payload = bytearray(make_uplink([(FRAME_TYPE_APDU, b"\x01\x02")]))
    payload[12] = 0xFF  # second frame header claims 510+ bytes
    payload[13] = 0x80
    with pytest.raises(UplinkError) as info:
        list(iter_info_frames(bytes(payload)))
    assert info.value.offset == 12


def test_scrub_zeroes_only_service_status_payloads() -> None:
    addresses = bytes(range(1, 31))
    payload = make_uplink([(FRAME_TYPE_APDU, b"\x11" * 20), (FRAME_TYPE_SERVICE_STATUS, addresses), (14, b"\x22" * 4)])
    scrubbed, n = scrub_service_status(payload)
    assert n == 1
    assert addresses not in scrubbed
    frames = list(iter_info_frames(scrubbed))
    assert [(f.frame_type, f.data) for f in frames] == [
        (FRAME_TYPE_APDU, b"\x11" * 20),
        (FRAME_TYPE_SERVICE_STATUS, bytes(30)),
        (14, b"\x22" * 4),
    ]
    assert scrubbed[:8] == payload[:8]


def test_scrub_zeroes_the_tail_of_a_malformed_frame_list() -> None:
    payload = bytearray(make_uplink([(FRAME_TYPE_APDU, b"\x11" * 4)]))
    payload[14] = 0xFF
    payload[15] = 0x8F
    payload[16:40] = b"\x55" * 24
    scrubbed, n = scrub_service_status(bytes(payload))
    assert n == 1
    assert scrubbed[:14] == bytes(payload[:14])
    assert scrubbed[14:] == bytes(432 - 14)


def test_scrub_leaves_clean_uplinks_unchanged() -> None:
    payload = make_uplink([(FRAME_TYPE_APDU, b"\x11" * 20)])
    assert scrub_service_status(payload) == (payload, 0)
