from __future__ import annotations

import pytest

from fisb_server.decode.dlac import ALPHABET, ETX, RS, TAB_CODE, decode_dlac, encode_dlac, split_records


def test_alphabet_shape() -> None:
    assert len(ALPHABET) == 64
    assert ALPHABET[0] == ETX
    assert ALPHABET[1:27] == "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    assert ALPHABET[TAB_CODE] == "\t"
    assert ALPHABET[30] == "\n"
    assert ALPHABET[48:58] == "0123456789"


def test_four_characters_pack_into_three_bytes() -> None:
    # 'A'=1, 'B'=2, 'C'=3, 'D'=4 -> 000001 000010 000011 000100
    assert decode_dlac(bytes([0x04, 0x20, 0xC4])) == "ABCD"
    assert encode_dlac("ABCD") == bytes([0x04, 0x20, 0xC4])


def test_tab_inserts_a_run_of_spaces() -> None:
    data = encode_dlac("FT 3000      9000")
    assert decode_dlac(data).rstrip(ETX) == "FT 3000      9000"
    # The six-space run is TAB followed by a count, not six separate codes.
    codes = [(int.from_bytes(data, "big") >> (len(data) * 8 - 6 * (i + 1))) & 0x3F for i in range(len(data) * 8 // 6)]
    assert TAB_CODE in codes
    assert codes[codes.index(TAB_CODE) + 1] == 6


@pytest.mark.parametrize(
    "text",
    [
        "METAR KSEA 071753Z 18012G20KT 10SM -RA BKN025 OVC040 09/06 A2992 RMK AO2=",
        "TAF KSEA 071720Z 0718/0824 19012KT P6SM BKN030\n     FM072200 20015G25KT 5SM -RA OVC015=",
        "A  B   C" + " " * 63 + "D",
    ],
)
def test_round_trip(text: str) -> None:
    assert decode_dlac(encode_dlac(text)).rstrip(ETX) == text


def test_encode_rejects_characters_outside_the_alphabet() -> None:
    with pytest.raises(ValueError, match="no DLAC code"):
        encode_dlac("TEMP 5°C")


def test_split_records_drops_control_characters_and_empties() -> None:
    text = f"METAR KSEA 1={RS}{ETX}{ETX}{RS}TAF KSEA 2={ETX}\x1a"
    assert split_records(text) == ["METAR KSEA 1=", "TAF KSEA 2="]
