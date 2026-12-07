"""DLAC 6-bit text, as used by FIS-B text products (product 413).

Four 6-bit characters are packed into three bytes, most significant bits first. Character 28
(TAB) is a run-length code: the next 6-bit character is the number of spaces to insert. Sources:
docs/fisb-notes.md §4. The alphabet matches both mutability/dump978 and rand-projects/fisb-decode;
the TAB rule follows fisb-decode (BSD-2-Clause-Patent, see THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

ETX = "\x03"  # end of text
NC = "\x1a"  # null character
RS = "\x1e"  # record separator

ALPHABET = ETX + "ABCDEFGHIJKLMNOPQRSTUVWXYZ" + NC + "\t" + RS + "\n" + "| !\"#$%&'()*+,-./" + "0123456789" + ":;<=>?"
TAB_CODE = 28

assert len(ALPHABET) == 64
assert ALPHABET[TAB_CODE] == "\t"

_INDEX = {ch: i for i, ch in enumerate(ALPHABET) if ch != "\t"}


def _codes(data: bytes) -> list[int]:
    nchars = len(data) * 8 // 6
    value = int.from_bytes(data, "big")
    total = len(data) * 8
    return [(value >> (total - 6 * (i + 1))) & 0x3F for i in range(nchars)]


def decode_dlac(data: bytes) -> str:
    """Decode DLAC bytes to text. ETX, NC and RS are kept so callers can split records."""
    out: list[str] = []
    expect_count = False
    for code in _codes(data):
        if expect_count:
            out.append(" " * code)
            expect_count = False
        elif code == TAB_CODE:
            expect_count = True
        else:
            out.append(ALPHABET[code])
    return "".join(out)


def split_records(text: str) -> list[str]:
    """Split decoded DLAC text into records, dropping control characters and empty records."""
    records = []
    for chunk in text.split(RS):
        cleaned = chunk.replace(ETX, "").replace(NC, "").strip()
        if cleaned:
            records.append(cleaned)
    return records


def encode_dlac(text: str) -> bytes:
    """Encode text as DLAC (for tests and synthetic fixtures).

    Runs of 2 to 63 spaces are encoded with TAB. Characters outside the alphabet are rejected;
    lowercase letters are upper-cased. The result is padded with ETX to whole bytes.
    """
    codes: list[int] = []
    i = 0
    text = text.upper()
    while i < len(text):
        ch = text[i]
        if ch == " ":
            run = 1
            while i + run < len(text) and text[i + run] == " " and run < 63:
                run += 1
            if run >= 2:
                codes += [TAB_CODE, run]
                i += run
                continue
        if ch not in _INDEX:
            raise ValueError(f"character {ch!r} has no DLAC code")
        codes.append(_INDEX[ch])
        i += 1
    while len(codes) % 4:
        codes.append(0)
    value = 0
    for code in codes:
        value = (value << 6) | code
    return value.to_bytes(len(codes) * 6 // 8, "big")
