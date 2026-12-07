"""FIS-B product identifiers. Sources: docs/fisb-notes.md §4."""

from __future__ import annotations

NEXRAD_REGIONAL = 63
NEXRAD_CONUS = 64
ICING_LOW = 70
ICING_HIGH = 71
CLOUD_TOPS = 84
TURBULENCE_LOW = 90
TURBULENCE_HIGH = 91
LIGHTNING = 103
TEXT = 413

GLOBAL_BLOCK_PRODUCTS = frozenset(
    {NEXRAD_REGIONAL, NEXRAD_CONUS, ICING_LOW, ICING_HIGH, CLOUD_TOPS, TURBULENCE_LOW, TURBULENCE_HIGH, LIGHTNING}
)
"""Products using the global block representation."""

SCALED_BLOCK_PRODUCTS = frozenset({NEXRAD_REGIONAL, NEXRAD_CONUS, CLOUD_TOPS, LIGHTNING})
"""Global block products whose header carries a hemisphere bit and scale factor."""

AVIATION_ONLY_PRODUCTS = frozenset({8, 11, 12, 13, 15, 16, 17})
"""NOTAM/TFR, AIRMET, SIGMET, SUA, CWA, TRA, TMOA: counted, never decoded."""

PRODUCT_NAMES = {
    8: "NOTAM-TFR",
    11: "AIRMET",
    12: "SIGMET",
    13: "SUA",
    14: "G-AIRMET",
    15: "CWA",
    16: "NOTAM-TRA",
    17: "NOTAM-TMOA",
    NEXRAD_REGIONAL: "NEXRAD regional",
    NEXRAD_CONUS: "NEXRAD CONUS",
    ICING_LOW: "icing low",
    ICING_HIGH: "icing high",
    CLOUD_TOPS: "cloud tops",
    TURBULENCE_LOW: "turbulence low",
    TURBULENCE_HIGH: "turbulence high",
    LIGHTNING: "lightning",
    TEXT: "text",
}

TEXT_KINDS = ("METAR", "SPECI", "TAF.AMD", "TAF AMD", "TAF COR", "TAF", "WINDS", "PIREP")


def product_name(product_id: int) -> str:
    return PRODUCT_NAMES.get(product_id, f"product {product_id}")


def text_kind(record: str) -> str:
    """Classify a product-413 text record by its leading keyword."""
    for kind in TEXT_KINDS:
        if record.startswith(kind):
            return kind
    return "OTHER"
