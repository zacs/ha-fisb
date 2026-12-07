from __future__ import annotations

import gzip
from datetime import UTC, datetime
from pathlib import Path

from fisb_server.decode.uplink import FRAME_TYPE_APDU, FRAME_TYPE_SERVICE_STATUS
from fisb_server.ingest import Metadata, RawUplink, file_lines, parse_line
from fisb_server.recorder import Recorder, recording_name

from helpers import make_uplink, uplink_line

T0 = datetime(2026, 12, 7, 14, 59, 50, tzinfo=UTC).timestamp()


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _uplink(**fields: object) -> RawUplink:
    payload = make_uplink([(FRAME_TYPE_APDU, b"\x01" * 10), (FRAME_TYPE_SERVICE_STATUS, b"\xab\xcd\xef" * 4)])
    parsed = parse_line(uplink_line(payload, **fields))
    assert isinstance(parsed, RawUplink)
    return parsed


def test_recording_name() -> None:
    assert recording_name(T0) == "uplink-20261207T14Z.txt.gz"


def test_writes_scrubbed_uplinks_and_metadata(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, clock=Clock(T0))
    rec.write_metadata(Metadata({"program": "dump978-fa", "version": "v11.1"}))
    rec.write_uplink(_uplink(rs=2, t="1796652500.980"))
    rec.close()
    lines = gzip.decompress((tmp_path / "uplink-20261207T14Z.txt.gz").read_bytes()).decode().splitlines()
    assert lines[0] == "!program=dump978-fa;version=v11.1;"
    assert lines[1].startswith("+")
    assert "abcdef" not in lines[1]
    assert lines[1].endswith(";rs=2;t=1796652500.980;")
    assert rec.frames_scrubbed == 1
    assert rec.lines_written == 2


def test_adds_a_timestamp_when_dump978_gave_none(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, clock=Clock(T0))
    rec.write_uplink(_uplink(rs=0))
    rec.close()
    up = parse_line(next(file_lines(tmp_path.glob("*.gz"))))
    assert isinstance(up, RawUplink)
    assert up.rx_time == round(T0, 3)


def test_rotates_by_utc_hour_and_appends_after_restart(tmp_path: Path) -> None:
    clock = Clock(T0)
    rec = Recorder(tmp_path, clock=clock)
    rec.write_uplink(_uplink())
    clock.t += 20  # 15:00:10
    rec.write_uplink(_uplink())
    rec.close()
    rec = Recorder(tmp_path, clock=clock)  # restart within the same hour
    rec.write_uplink(_uplink())
    rec.close()
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["uplink-20261207T14Z.txt.gz", "uplink-20261207T15Z.txt.gz"]
    assert len(list(file_lines([tmp_path / names[1]]))) == 2


def test_prune_respects_retention(tmp_path: Path) -> None:
    for name in ["uplink-20261120T10Z.txt.gz", "uplink-20261123T15Z.txt.gz", "uplink-20261206T00Z.txt.gz", "notes.txt"]:
        (tmp_path / name).write_bytes(b"")
    rec = Recorder(tmp_path, retention_days=14, clock=Clock(T0))
    removed = rec.prune()
    assert [p.name for p in removed] == ["uplink-20261120T10Z.txt.gz"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "notes.txt",
        "uplink-20261123T15Z.txt.gz",
        "uplink-20261206T00Z.txt.gz",
    ]


def test_prune_without_directory(tmp_path: Path) -> None:
    assert Recorder(tmp_path / "missing").prune() == []
