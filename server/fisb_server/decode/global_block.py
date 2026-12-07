"""Global block representation: header and geometry (NEXRAD, lightning, cloud tops, ...).

Block header, bytes 0-2 of the product payload:

* bit 7 of byte 0: element ID. 1 = run-length encoded bins, 0 = empty-block bitmap.
* bit 6: southern hemisphere (products 63/64/84/103).
* bits 5-4: scale factor. 0 high, 1 medium, 2 low, 3 reserved (products 63/64/84/103).
  For icing and turbulence (70/71/90/91) bits 6-4 are an altitude level instead.
* bits 3-0 of byte 0 and bytes 1-2: 20-bit block number.

High-resolution blocks are 48' of longitude by 4' of latitude, 450 to a ring, numbered eastward
from 0 E and northward from the equator. North of 60 degrees only even numbers are used and
blocks are 96' wide. Medium and low resolution use the same numbering to place the north-west
corner, with every dimension 5x or 9x larger. Each block holds 32 x 4 bins, west to east, then
north to south. Sources: docs/fisb-notes.md §6.
"""

from __future__ import annotations

from dataclasses import dataclass

from fisb_server.decode.products import SCALED_BLOCK_PRODUCTS

BLOCKS_PER_RING = 450
HIGH_LATITUDE_BLOCK = 405000  # first block at 60 degrees north
BLOCK_WIDTH_ARCMIN = 48.0
BLOCK_HEIGHT_ARCMIN = 4.0
BINS_PER_ROW = 32
BIN_ROWS = 4
SCALE_MULTIPLIER = {0: 1.0, 1: 5.0, 2: 9.0}


class BlockError(ValueError):
    """The bytes are not a usable global block."""


@dataclass(frozen=True, slots=True)
class BlockHeader:
    run_length: bool
    """True: run-length encoded bins follow. False: an empty-block bitmap follows."""
    southern: bool
    scale: int
    """0 high, 1 medium, 2 low. Always 1 for icing/turbulence, whose bits hold altitude."""
    altitude_level: int | None
    """Raw altitude level (icing/turbulence only)."""
    block_number: int


@dataclass(frozen=True, slots=True)
class BlockBounds:
    north: float
    south: float
    west: float
    east: float
    """Degrees. West/east are in -180..180; a block never straddles the antimeridian here."""


def parse_block_header(product_id: int, payload: bytes) -> BlockHeader:
    if len(payload) < 3:
        raise BlockError("global block payload too short")
    b0 = payload[0]
    block_number = ((b0 & 0x0F) << 16) | (payload[1] << 8) | payload[2]
    if product_id in SCALED_BLOCK_PRODUCTS:
        scale = (b0 >> 4) & 0x03
        if scale == 3:
            raise BlockError("reserved scale factor 3")
        return BlockHeader(
            run_length=bool(b0 & 0x80),
            southern=bool(b0 & 0x40),
            scale=scale,
            altitude_level=None,
            block_number=block_number,
        )
    return BlockHeader(
        run_length=bool(b0 & 0x80),
        southern=False,
        scale=1,  # icing and turbulence are medium resolution (fisb-decode)
        altitude_level=(b0 >> 4) & 0x07,
        block_number=block_number,
    )


def block_bounds(block_number: int, scale: int, southern: bool = False) -> BlockBounds:
    """Geographic bounds of a block."""
    if scale not in SCALE_MULTIPLIER:
        raise BlockError(f"bad scale factor {scale}")
    mult = SCALE_MULTIPLIER[scale]
    high_lat = block_number >= HIGH_LATITUDE_BLOCK
    if high_lat:
        block_number &= ~1
    row, col = divmod(block_number, BLOCKS_PER_RING)
    width = (2 * BLOCK_WIDTH_ARCMIN if high_lat else BLOCK_WIDTH_ARCMIN) * mult / 60.0
    height = BLOCK_HEIGHT_ARCMIN * mult / 60.0
    west = col * BLOCK_WIDTH_ARCMIN / 60.0
    if west >= 180.0:
        west -= 360.0
    base = row * BLOCK_HEIGHT_ARCMIN / 60.0
    if southern:
        north, south = -base, -base - height
    else:
        # The block number names a high-resolution cell; its north-west corner anchors the
        # block, which extends south and east by the scaled size (mutability/dump978 geometry).
        north = base + BLOCK_HEIGHT_ARCMIN / 60.0
        south = north - height
    return BlockBounds(north=north, south=south, west=west, east=west + width)
