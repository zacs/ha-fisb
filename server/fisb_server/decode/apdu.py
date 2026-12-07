"""FIS-B APDU header (DO-358B layout).

Bit layout, counted from the most significant bit of the first byte:

====  ========================================================================
bits  field
====  ========================================================================
0-2   reserved (A/G/P flags in DO-267A)
3-13  product ID (11 bits)
14    S: segmentation flag
15-16 time option. 0: hours+minutes. 2: month+day+hours+minutes.
      1 and 3 mean different things in DO-267A and are not sent under DO-358B.
...   [month (4), day (5)] if time option is 2
...   hours (5), minutes (6)
...   [product file ID (10), file length (9), APDU number (9)] if S is set
====  ========================================================================

The payload starts at the next whole byte. Sources: docs/fisb-notes.md §3. The DO-358B reading
of the time option and segmentation block follows rand-projects/fisb-decode
(BSD-2-Clause-Patent, Copyright (C) 2020-2021 Michael Barnes); see THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

from dataclasses import dataclass


class ApduError(ValueError):
    """The bytes are not a usable APDU."""


@dataclass(frozen=True, slots=True)
class Segment:
    product_file_id: int
    product_file_length: int
    apdu_number: int


@dataclass(frozen=True, slots=True)
class ApduHeader:
    product_id: int
    time_option: int
    month: int | None
    day: int | None
    hour: int
    minute: int
    segment: Segment | None
    payload_offset: int
    """Index of the first payload byte within the frame data."""

    @property
    def hhmm(self) -> str:
        return f"{self.hour:02d}:{self.minute:02d}"


def _bits(data: bytes, start: int, length: int) -> int:
    """Read ``length`` bits starting at bit ``start`` (MSB first)."""
    end = start + length
    nbytes = (end + 7) // 8
    if nbytes > len(data):
        raise ApduError("APDU header truncated")
    value = int.from_bytes(data[:nbytes], "big")
    return (value >> (nbytes * 8 - end)) & ((1 << length) - 1)


def parse_apdu_header(frame: bytes) -> ApduHeader:
    """Parse the APDU header at the start of a type-0 information frame."""
    product_id = _bits(frame, 3, 11)
    s_flag = _bits(frame, 14, 1)
    time_option = _bits(frame, 15, 2)
    if time_option in (1, 3):
        raise ApduError(f"time option {time_option} is not used by DO-358B")
    pos = 17
    month = day = None
    if time_option == 2:
        month = _bits(frame, pos, 4)
        day = _bits(frame, pos + 4, 5)
        pos += 9
    hour = _bits(frame, pos, 5)
    minute = _bits(frame, pos + 5, 6)
    pos += 11
    segment = None
    if s_flag:
        segment = Segment(
            product_file_id=_bits(frame, pos, 10),
            product_file_length=_bits(frame, pos + 10, 9),
            apdu_number=_bits(frame, pos + 19, 9),
        )
        pos += 28
    payload_offset = (pos + 7) // 8
    if payload_offset > len(frame):
        raise ApduError("APDU header truncated")
    if hour > 23 or minute > 59:
        raise ApduError(f"APDU time {hour:02d}:{minute:02d} out of range")
    return ApduHeader(
        product_id=product_id,
        time_option=time_option,
        month=month,
        day=day,
        hour=hour,
        minute=minute,
        segment=segment,
        payload_offset=payload_offset,
    )
