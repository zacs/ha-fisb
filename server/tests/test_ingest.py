from __future__ import annotations

import asyncio
import gzip
from pathlib import Path

import pytest

from fisb_server.ingest import DOWNLINK, MALFORMED, Metadata, RawUplink, file_lines, parse_line, tcp_lines

from helpers import free_port, make_uplink, uplink_line


def test_uplink_line() -> None:
    payload = make_uplink()
    parsed = parse_line(uplink_line(payload, rs=3, rssi=-21.4, t="1796652500.980"))
    assert isinstance(parsed, RawUplink)
    assert parsed.payload == payload
    assert (parsed.rs_errors, parsed.rssi, parsed.rx_time) == (3, -21.4, 1796652500.98)


def test_downlinks_are_recognised_without_parsing() -> None:
    assert parse_line("-00a66ef135445d525a0c0519119021204800;rs=1;\n") is DOWNLINK
    assert parse_line("-not even hex") is DOWNLINK


def test_metadata_line() -> None:
    parsed = parse_line("!program=dump978-fa;version=v11.1;fecfix=1;\n")
    assert isinstance(parsed, Metadata)
    assert parsed.fields == {"program": "dump978-fa", "version": "v11.1", "fecfix": "1"}


@pytest.mark.parametrize("line", ["", "\n", "   \n", "# comment\n"])
def test_ignored_lines(line: str) -> None:
    assert parse_line(line) is None


@pytest.mark.parametrize("line", ["+abcd;\n", "+" + "zz" * 432 + ";\n", "*hello\n"])
def test_malformed_lines(line: str) -> None:
    assert parse_line(line) is MALFORMED


def test_to_line_round_trip() -> None:
    up = parse_line(uplink_line(make_uplink(), rs=0, t="1.5"))
    assert isinstance(up, RawUplink)
    assert parse_line(up.to_line()) == up


def test_file_lines_reads_plain_and_gzip(tmp_path: Path) -> None:
    plain = tmp_path / "a.txt"
    plain.write_text("one\ntwo\n")
    gz = tmp_path / "b.txt.gz"
    with gzip.open(gz, "wt") as fh:
        fh.write("three\n")
    assert list(file_lines([plain, gz])) == ["one\n", "two\n", "three\n"]


def test_file_lines_survives_a_truncated_gzip(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    whole = gzip.compress(("".join(f"line {i}\n" for i in range(2000))).encode())
    cut = tmp_path / "cut.txt.gz"
    cut.write_bytes(whole[: len(whole) // 2])
    after = tmp_path / "after.txt"
    after.write_text("next file\n")
    lines = list(file_lines([cut, after]))
    assert lines[0] == "line 0\n"
    assert lines[-1] == "next file\n"
    assert "truncated" in caplog.text


async def test_tcp_lines_reconnects() -> None:
    port = free_port()
    connections = 0

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal connections
        connections += 1
        writer.write(f"line {connections}\n".encode())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", port)
    stop = asyncio.Event()
    states: list[bool] = []
    got: list[str] = []
    async with server:
        async for line in tcp_lines(
            "127.0.0.1", port, stop, on_connect=states.append, min_backoff=0.01, max_backoff=0.02
        ):
            got.append(line)
            if len(got) == 2:
                stop.set()
    assert got == ["line 1\n", "line 2\n"]
    assert states[:3] == [True, False, True]


async def test_tcp_lines_stops_while_waiting_for_a_server() -> None:
    stop = asyncio.Event()

    async def consume() -> list[str]:
        return [line async for line in tcp_lines("127.0.0.1", free_port(), stop, min_backoff=0.01)]

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    stop.set()
    assert await asyncio.wait_for(task, 2) == []
