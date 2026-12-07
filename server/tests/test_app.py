"""End to end: the service supervises a fake dump978-fa that replays a real capture."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from fisb_server.app import Service
from fisb_server.config import load_config
from fisb_server.ingest import file_lines

from helpers import FA_SAMPLE, free_port

FAKE = Path(__file__).parent / "fake_dump978.py"


async def test_service_records_uplinks_and_drops_downlinks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FAKE_DUMP978_MODE", "serve")
    monkeypatch.setenv("FAKE_DUMP978_FEED", str(FA_SAMPLE))
    cfg = load_config(
        env={
            "FISB_RECEIVER_SDR_SERIAL": "00000978",
            "FISB_RECEIVER_DUMP978_BINARY": f"{sys.executable} -I {FAKE}",
            "FISB_RECEIVER_RAW_BIND": f"127.0.0.1:{free_port()}",
            "FISB_STORAGE_DATA_DIR": str(tmp_path),
            "FISB_RECORDING_ENABLED": "true",
            "FISB_RECORDING_DIR": str(tmp_path / "recordings"),
            "FISB_HOME_LATITUDE": "47.61",
            "FISB_HOME_LONGITUDE": "-122.33",
        }
    )
    service = Service(cfg)
    task = asyncio.create_task(service.run())

    async def until_all_received() -> None:
        while service.total_uplinks < 704 or service.total_downlinks_dropped < 704:
            await asyncio.sleep(0.05)

    await asyncio.wait_for(until_all_received(), 30)
    service.tick()
    service.stop.set()
    await asyncio.wait_for(task, 30)

    recordings = sorted((tmp_path / "recordings").glob("uplink-*.txt.gz"))
    lines = list(file_lines(recordings))
    assert sum(line.startswith("+") for line in lines) == 704
    assert sum(line.startswith("!") for line in lines) == 1
    assert not any(line.startswith("-") for line in lines)
    assert "00a66ef135445d525a0c" not in "".join(lines)

    status = json.loads((tmp_path / "status.json").read_text())
    assert status["not_for_flight_use"] is True
    assert status["uplinks_total"] == 704
    assert status["downlinks_dropped_total"] == 704
    assert status["receiver"]["sdr_serial"] == "00000978"
    assert status["receiver"]["state"] == "stopped"
    assert status["last_interval"] is not None  # the short interval that ended at shutdown
    assert "47.61" not in json.dumps(status)

    stats = list((tmp_path / "recordings").glob("stats-*.jsonl"))
    assert len(stats) == 1
    records = [json.loads(line) for line in stats[0].read_text().splitlines()]
    assert sum(r["uplinks"] for r in records) == 704
    assert sum(r["downlinks_dropped"] for r in records) == 704
    assert records[0]["products"]["63"] == 200


def test_watchdog_restarts_a_silent_receiver(tmp_path: Path) -> None:
    now = [1000.0]
    cfg = load_config(
        env={
            "FISB_RECEIVER_SDR_SERIAL": "1",
            "FISB_STORAGE_DATA_DIR": str(tmp_path),
            "FISB_RECEIVER_WATCHDOG_SECONDS": "60",
        }
    )
    service = Service(cfg, clock=lambda: now[0])
    assert service.supervisor is not None
    service.supervisor.status.state = "running"
    reasons: list[str] = []
    service.supervisor.request_restart = reasons.append  # type: ignore[method-assign]
    now[0] += 59
    service.tick()
    assert reasons == []
    now[0] += 2
    service.tick()
    assert reasons == ["no uplinks for 60 s"]
    now[0] += 61
    service.tick()
    assert len(reasons) == 1  # the interval doubles after each restart
    now[0] += 60
    service.tick()
    assert reasons[-1] == "no uplinks for 120 s"
