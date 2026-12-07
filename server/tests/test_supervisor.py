from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from fisb_server.config import ReceiverConfig
from fisb_server.supervisor import Dump978Supervisor, dump978_args

from helpers import free_port

FAKE = Path(__file__).parent / "fake_dump978.py"


def _cfg(**kwargs: object) -> ReceiverConfig:
    cfg = ReceiverConfig(
        sdr_serial="00000978", dump978_binary=f"{sys.executable} -I {FAKE}", raw_bind=f"127.0.0.1:{free_port()}"
    )
    for key, value in kwargs.items():
        setattr(cfg, key, value)
    return cfg


async def _until(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    async def wait() -> None:
        while not condition():
            await asyncio.sleep(0.02)

    await asyncio.wait_for(wait(), timeout)


def test_dongle_is_selected_by_serial() -> None:
    args = dump978_args(ReceiverConfig(sdr_serial="00000978"))
    assert args == ["dump978-fa", "--sdr", "driver=rtlsdr,serial=00000978", "--raw-port", "127.0.0.1:30978"]


@pytest.mark.parametrize(
    ("gain", "ppm", "extra"),
    [
        ("max", 0.0, []),
        ("auto", 0.0, ["--sdr-auto-gain"]),
        ("42.1", 0.0, ["--sdr-gain", "42.1"]),
        ("max", -1.5, ["--sdr-ppm", "-1.5"]),
    ],
)
def test_gain_and_ppm_flags(gain: str, ppm: float, extra: list[str]) -> None:
    args = dump978_args(ReceiverConfig(sdr_serial="X1", gain=gain, ppm=ppm))
    assert args[5:] == extra


async def test_missing_dongle_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_DUMP978_MODE", "nodevice")
    sup = Dump978Supervisor(_cfg(), min_backoff=0.05, max_backoff=0.1)
    stop = asyncio.Event()
    task = asyncio.create_task(sup.run(stop))
    await _until(lambda: sup.status.state == "no_device")
    assert sup.status.last_exit_code == 2
    assert "00000978" in sup.status.last_error
    assert "fisb probe" in sup.status.last_error
    await _until(lambda: sup.status.starts >= 2)  # keeps retrying, in case the dongle comes back
    stop.set()
    await asyncio.wait_for(task, 5)
    assert sup.status.state == "stopped"


async def test_crash_is_restarted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_DUMP978_MODE", "crash")
    sup = Dump978Supervisor(_cfg(), min_backoff=0.05, max_backoff=0.1)
    stop = asyncio.Event()
    task = asyncio.create_task(sup.run(stop))
    await _until(lambda: sup.status.starts >= 3)
    assert sup.status.last_error == "dump978-fa exited with code 1"
    stop.set()
    await asyncio.wait_for(task, 5)


async def test_restart_request_and_clean_stop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    argfile = tmp_path / "args.jsonl"
    monkeypatch.setenv("FAKE_DUMP978_MODE", "idle")
    monkeypatch.setenv("FAKE_DUMP978_ARGS", str(argfile))
    sup = Dump978Supervisor(_cfg(), min_backoff=0.05, max_backoff=0.1)
    stop = asyncio.Event()
    task = asyncio.create_task(sup.run(stop))
    await _until(lambda: any("listening" in line for line in sup.status.last_output))
    first = sup._proc
    sup.request_restart("test")
    await _until(lambda: sup.status.starts == 2 and any("listening" in line for line in sup.status.last_output))
    assert first is not None and first.returncode is not None
    stop.set()
    await asyncio.wait_for(task, 10)
    assert sup._proc is not None and sup._proc.returncode is not None
    assert sup.status.state == "stopped"
    assert all("driver=rtlsdr,serial=00000978" in line for line in argfile.read_text().splitlines())
