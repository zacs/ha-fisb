"""Supervision of the dump978-fa child process (internal receiver mode).

dump978-fa is started on the dongle selected by its EEPROM serial (never by index) and serves
raw messages on a local TCP port. If it exits, it is restarted with exponential backoff. A
missing dongle is recognised from dump978-fa's error output and reported as such.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from fisb_server.config import ReceiverConfig

_LOGGER = logging.getLogger(__name__)

NO_DEVICE_PATTERN = re.compile(r"No matching SoapySDR device found|No RTL-SDR devices found", re.I)
STABLE_SECONDS = 60.0
MIN_BACKOFF = 2.0
MAX_BACKOFF = 300.0
TERMINATE_TIMEOUT = 5.0


def dump978_args(cfg: ReceiverConfig) -> list[str]:
    """Command line for dump978-fa. The dongle is always selected by serial."""
    args = shlex.split(cfg.dump978_binary)
    args += ["--sdr", f"driver=rtlsdr,serial={cfg.sdr_serial}", "--raw-port", cfg.raw_bind]
    if cfg.gain == "auto":
        args.append("--sdr-auto-gain")
    elif cfg.gain != "max":
        args += ["--sdr-gain", cfg.gain]
    if cfg.ppm:
        args += ["--sdr-ppm", f"{cfg.ppm:g}"]
    return args


@dataclass
class ReceiverState:
    state: str = "starting"
    """starting | running | no_device | exited | stopped"""
    starts: int = 0
    last_exit_code: int | None = None
    last_error: str | None = None
    started_at: float | None = None
    last_output: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "starts": self.starts,
            "last_exit_code": self.last_exit_code,
            "last_error": self.last_error,
            "started_at": self.started_at,
        }


class Dump978Supervisor:
    def __init__(
        self,
        cfg: ReceiverConfig,
        *,
        clock: Callable[[], float] = time.time,
        min_backoff: float = MIN_BACKOFF,
        max_backoff: float = MAX_BACKOFF,
    ) -> None:
        self.cfg = cfg
        self.status = ReceiverState()
        self._clock = clock
        self._min_backoff = min_backoff
        self._max_backoff = max_backoff
        self._proc: asyncio.subprocess.Process | None = None
        self._restart = asyncio.Event()

    def request_restart(self, reason: str) -> None:
        """Ask for dump978-fa to be restarted (e.g. by the no-uplink watchdog)."""
        if self._proc is not None and self._proc.returncode is None:
            _LOGGER.warning("restarting dump978-fa: %s", reason)
            self._restart.set()

    async def run(self, stop: asyncio.Event) -> None:
        backoff = self._min_backoff
        args = dump978_args(self.cfg)
        while not stop.is_set():
            self.status.state = "starting"
            self.status.starts += 1
            self._restart.clear()
            _LOGGER.info("starting %s", shlex.join(args))
            started = time.monotonic()
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    *args,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
            except OSError as err:
                self.status.state = "exited"
                self.status.last_error = f"cannot start dump978-fa: {err}"
                _LOGGER.error("%s", self.status.last_error)
            else:
                self.status.state = "running"
                self.status.started_at = self._clock()
                self.status.last_output = []
                code = await self._watch(stop)
                self.status.last_exit_code = code
                if stop.is_set():
                    break
                output = "\n".join(self.status.last_output)
                if NO_DEVICE_PATTERN.search(output):
                    self.status.state = "no_device"
                    self.status.last_error = (
                        f"RTL-SDR with serial {self.cfg.sdr_serial} not found or busy. "
                        "List connected dongles with: docker compose run --rm fisb probe"
                    )
                    _LOGGER.error("%s", self.status.last_error)
                else:
                    self.status.state = "exited"
                    self.status.last_error = f"dump978-fa exited with code {code}"
                    _LOGGER.warning("%s", self.status.last_error)
            if time.monotonic() - started > STABLE_SECONDS:
                backoff = self._min_backoff
            _LOGGER.info("restarting dump978-fa in %.0f s", backoff)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=backoff)
            backoff = min(backoff * 2, self._max_backoff)
        self.status.state = "stopped"

    async def _watch(self, stop: asyncio.Event) -> int | None:
        """Relay output until the process exits, or stop it on request. Returns its exit code."""
        proc = self._proc
        assert proc is not None
        assert proc.stdout is not None
        output = asyncio.ensure_future(self._relay_output(proc))
        waiters = {
            asyncio.ensure_future(proc.wait()),
            asyncio.ensure_future(stop.wait()),
            asyncio.ensure_future(self._restart.wait()),
        }
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waiters:
                w.cancel()
        if proc.returncode is None:
            await self._terminate(proc)
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(output, timeout=2.0)
        return proc.returncode

    async def _relay_output(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        while True:
            try:
                raw = await proc.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError):
                continue
            if not raw:
                return
            text = raw.decode("utf-8", errors="replace").rstrip()
            if text:
                _LOGGER.info("[dump978-fa] %s", text)
                self.status.last_output = [*self.status.last_output, text][-20:]

    async def _terminate(self, proc: asyncio.subprocess.Process) -> None:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=TERMINATE_TIMEOUT)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
