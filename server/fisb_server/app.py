"""The running service (``fisb run``).

M0 scope: supervise dump978-fa (internal mode) or connect to an external dump978, read raw
uplinks, drop aircraft downlinks, record uplinks (optional), and log per-interval reception
statistics. Later milestones add decoding into the store, the forecast engine and the API.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fisb_server import __version__
from fisb_server.config import Config, redacted
from fisb_server.decode.uplink import UplinkError
from fisb_server.ingest import DOWNLINK, Metadata, RawUplink, tcp_lines
from fisb_server.recorder import Recorder
from fisb_server.supervisor import Dump978Supervisor
from fisb_server.survey import Survey

_LOGGER = logging.getLogger(__name__)

STATUS_FILE = "status.json"
MAX_WATCHDOG_SECONDS = 3600


def _iso(t: float | None) -> str | None:
    return None if t is None else datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds")


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class Service:
    def __init__(self, cfg: Config, *, clock=time.time) -> None:
        self.cfg = cfg
        self._clock = clock
        self.stop = asyncio.Event()
        self.data_dir = Path(cfg.storage.data_dir)
        self.supervisor = Dump978Supervisor(cfg.receiver, clock=clock) if cfg.receiver.mode == "internal" else None
        self.recorder = (
            Recorder(cfg.recording.dir, retention_days=cfg.recording.retention_days, clock=clock)
            if cfg.recording.enabled
            else None
        )
        self.interval = Survey()
        self.interval_start = clock()
        self.last_snapshot: Survey | None = None
        self.total_uplinks = 0
        self.total_downlinks_dropped = 0
        self.last_uplink: float | None = None
        self.raw_connected = False
        self.started = clock()
        self._watchdog_seconds = cfg.receiver.watchdog_seconds
        self._watchdog_since = clock()

    # ---------------------------------------------------------------- lines

    def handle_line(self, line: str) -> None:
        """Process one raw line. Aircraft downlinks are counted and discarded unparsed."""
        now = self._clock()
        try:
            parsed = self.interval.add_line(line, now)
        except UplinkError as err:
            _LOGGER.debug("bad uplink: %s", err)
            return
        if parsed is DOWNLINK:
            self.total_downlinks_dropped += 1
        elif isinstance(parsed, Metadata):
            if self.recorder is not None:
                self.recorder.write_metadata(parsed)
        elif isinstance(parsed, RawUplink):
            self.total_uplinks += 1
            self.last_uplink = now
            self._watchdog_seconds = self.cfg.receiver.watchdog_seconds
            self._watchdog_since = now
            if self.recorder is not None:
                self.recorder.write_uplink(parsed)

    # ---------------------------------------------------------------- tasks

    async def _ingest(self) -> None:
        host, port = self.cfg.raw_host_port()

        def on_connect(up: bool) -> None:
            self.raw_connected = up

        async for line in tcp_lines(host, port, self.stop, on_connect=on_connect):
            self.handle_line(line)

    async def _periodic(self) -> None:
        interval = self.cfg.logging.stats_interval_seconds
        last_prune = 0.0
        while not self.stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.stop.wait(), timeout=interval)
            self.tick()
            now = self._clock()
            if self.recorder is not None and now - last_prune > 3600:
                self.recorder.prune()
                last_prune = now

    def tick(self) -> None:
        """End a statistics interval: log it, persist it, check the watchdog."""
        now = self._clock()
        snapshot = self.interval
        elapsed = now - self.interval_start
        self.interval = Survey()
        self.interval_start = now
        self.last_snapshot = snapshot
        _LOGGER.info("last %.0fs: %s", elapsed, snapshot.summary_line())
        if self.recorder is not None:
            self.recorder.flush()
            self._append_stats(now, snapshot)
        self._write_status(now, snapshot)
        self._check_watchdog(now)

    def _check_watchdog(self, now: float) -> None:
        if self.supervisor is None or self.supervisor.status.state != "running":
            self._watchdog_since = now
            return
        if now - self._watchdog_since >= self._watchdog_seconds:
            self.supervisor.request_restart(f"no uplinks for {self._watchdog_seconds} s")
            self._watchdog_since = now
            self._watchdog_seconds = min(self._watchdog_seconds * 2, MAX_WATCHDOG_SECONDS)

    def _append_stats(self, now: float, snapshot: Survey) -> None:
        assert self.recorder is not None
        path = self.recorder.directory / f"stats-{datetime.fromtimestamp(now, UTC):%Y%m%d}.jsonl"
        record = {"time": _iso(now), **snapshot.to_dict()}
        try:
            self.recorder.directory.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, separators=(",", ":")) + "\n")
        except OSError as err:
            _LOGGER.warning("cannot write %s: %s", path, err)

    def status(self, now: float, snapshot: Survey | None = None) -> dict[str, Any]:
        return {
            "version": __version__,
            "not_for_flight_use": True,
            "updated": _iso(now),
            "started": _iso(self.started),
            "receiver": {
                "mode": self.cfg.receiver.mode,
                "sdr_serial": self.cfg.receiver.sdr_serial or None,
                "raw_connected": self.raw_connected,
                **(self.supervisor.status.to_dict() if self.supervisor else {}),
            },
            "last_uplink": _iso(self.last_uplink),
            "uplinks_total": self.total_uplinks,
            "downlinks_dropped_total": self.total_downlinks_dropped,
            "last_interval": None if snapshot is None else snapshot.to_dict(),
            "recording": {
                "enabled": self.recorder is not None,
                "file": str(self.recorder.current_file) if self.recorder and self.recorder.current_file else None,
                "lines_written": self.recorder.lines_written if self.recorder else 0,
                "service_status_frames_scrubbed": self.recorder.frames_scrubbed if self.recorder else 0,
            },
        }

    def _write_status(self, now: float, snapshot: Survey | None) -> None:
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write(self.data_dir / STATUS_FILE, json.dumps(self.status(now, snapshot), indent=2))
        except OSError as err:
            _LOGGER.warning("cannot write status file: %s", err)

    # ---------------------------------------------------------------- lifecycle

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        handled = []
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, self.stop.set)
                handled.append(sig)
        _LOGGER.info("fisb-server %s starting (not for flight use)", __version__)
        _LOGGER.info("config: %s", json.dumps(redacted(self.cfg)))
        tasks = [
            asyncio.create_task(self._ingest(), name="ingest"),
            asyncio.create_task(self._periodic(), name="periodic"),
        ]
        if self.supervisor is not None:
            tasks.append(asyncio.create_task(self.supervisor.run(self.stop), name="dump978"))
        try:
            await self.stop.wait()
        finally:
            self.stop.set()
            done, pending = await asyncio.wait(tasks, timeout=15)
            for task in pending:
                task.cancel()
            for task in done:
                if task.exception() is not None:
                    _LOGGER.error("task %s failed", task.get_name(), exc_info=task.exception())
            if self.recorder is not None:
                self.recorder.close()
            self._write_status(self._clock(), self.last_snapshot)
            for sig in handled:
                loop.remove_signal_handler(sig)
            _LOGGER.info("stopped")
