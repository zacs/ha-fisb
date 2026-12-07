"""Ground uplink (UAT) message structure.

A ground uplink is 432 bytes after FEC: an 8-byte UAT-specific header followed by 424 bytes of
application data, which holds a sequence of information frames. See docs/fisb-notes.md §2.

Information frame type 15 (service status) lists the 24-bit addresses of aircraft that receive
TIS-B/ADS-R service. That is aircraft data and out of scope: it is never decoded, and
:func:`scrub_service_status` zeroes it before anything is written to disk.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

UPLINK_LENGTH = 432
HEADER_LENGTH = 8
APP_DATA_LENGTH = UPLINK_LENGTH - HEADER_LENGTH

FRAME_TYPE_APDU = 0
FRAME_TYPE_CRL = 14
FRAME_TYPE_SERVICE_STATUS = 15

_GEO_SCALE = 360.0 / (1 << 24)


class UplinkError(ValueError):
    """The bytes are not a well-formed ground uplink."""

    def __init__(self, message: str, offset: int | None = None) -> None:
        super().__init__(message)
        self.offset = offset
        """For a malformed frame list: byte offset of the frame header that overran."""


@dataclass(frozen=True, slots=True)
class UplinkHeader:
    """The UAT-specific header of a ground uplink: where the ground station is."""

    latitude: float
    longitude: float
    position_valid: bool
    utc_coupled: bool
    app_data_valid: bool
    slot_id: int
    tisb_site_id: int

    @property
    def expected_rate(self) -> int:
        """Uplinks per second the station sends, by TIS-B site ID (fisb-decode, DO-358B)."""
        if self.tisb_site_id >= 13:
            return 4
        if self.tisb_site_id >= 10:
            return 3
        if self.tisb_site_id >= 5:
            return 2
        return 1

    @property
    def tier_guess(self) -> str:
        """Likely altitude tier. An inference from the site ID, not a documented mapping."""
        return {4: "high", 3: "medium", 2: "low", 1: "surface"}[self.expected_rate]

    @property
    def station_key(self) -> str:
        """Stable key for a ground station: its position, rounded to about 100 m."""
        return f"{self.latitude:.3f},{self.longitude:.3f}"


@dataclass(frozen=True, slots=True)
class InfoFrame:
    """One information frame inside the application data."""

    offset: int
    """Offset of the frame payload within the 432-byte uplink."""
    frame_type: int
    data: bytes


def _check_length(payload: bytes) -> None:
    if len(payload) != UPLINK_LENGTH:
        raise UplinkError(f"uplink must be {UPLINK_LENGTH} bytes, got {len(payload)}")


def parse_header(payload: bytes) -> UplinkHeader:
    """Parse the 8-byte UAT-specific header."""
    _check_length(payload)
    b = payload
    raw_lat = (b[0] << 15) | (b[1] << 7) | (b[2] >> 1)
    raw_lon = ((b[2] & 0x01) << 23) | (b[3] << 15) | (b[4] << 7) | (b[5] >> 1)
    lat = raw_lat * _GEO_SCALE
    if lat > 90.0:
        lat -= 180.0
    lon = raw_lon * _GEO_SCALE
    if lon > 180.0:
        lon -= 360.0
    return UplinkHeader(
        latitude=lat,
        longitude=lon,
        position_valid=bool(b[5] & 0x01),
        utc_coupled=bool(b[6] & 0x80),
        app_data_valid=bool(b[6] & 0x20),
        slot_id=b[6] & 0x1F,
        tisb_site_id=b[7] >> 4,
    )


def iter_info_frames(payload: bytes) -> Iterator[InfoFrame]:
    """Yield the information frames of an uplink, in order.

    Yields nothing when the header says the application data is not valid. Raises
    :class:`UplinkError` if a frame length runs past the end of the uplink; frames before the
    overrun have already been yielded.
    """
    _check_length(payload)
    if not payload[6] & 0x20:
        return
    pos = HEADER_LENGTH
    while pos + 2 <= UPLINK_LENGTH:
        length = (payload[pos] << 1) | (payload[pos + 1] >> 7)
        frame_type = payload[pos + 1] & 0x0F
        if length == 0 and frame_type == 0:
            return
        start = pos + 2
        end = start + length
        if end > UPLINK_LENGTH:
            raise UplinkError(f"info frame at byte {pos} overruns the uplink", offset=pos)
        yield InfoFrame(offset=start, frame_type=frame_type, data=payload[start:end])
        pos = end


def scrub_service_status(payload: bytes) -> tuple[bytes, int]:
    """Return the uplink with the payload of every service-status frame zeroed.

    Frame headers are kept, so the frame structure still parses. Returns the new payload and
    the number of frames scrubbed. If the frame list is malformed, everything from the faulty
    frame header to the end of the uplink is zeroed as well: it cannot be parsed, so it cannot
    be shown not to hold service-status data.
    """
    out = bytearray(payload)
    scrubbed = 0
    try:
        for frame in iter_info_frames(payload):
            if frame.frame_type == FRAME_TYPE_SERVICE_STATUS:
                out[frame.offset : frame.offset + len(frame.data)] = bytes(len(frame.data))
                scrubbed += 1
    except UplinkError as err:
        if err.offset is not None:
            out[err.offset :] = bytes(UPLINK_LENGTH - err.offset)
            scrubbed += 1
    return bytes(out), scrubbed
