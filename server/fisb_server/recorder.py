"""Recorder: raw uplinks to hourly gzip files, for fixtures and replay.

Writes dump978 raw lines: ``+`` uplinks (with service-status frames zeroed) and ``!`` metadata.
Aircraft downlinks never reach the recorder. Files are named ``uplink-YYYYMMDDTHHZ.txt.gz`` by
UTC hour; reopening the same hour after a restart appends a new gzip member, which gzip readers
handle transparently. Files older than the retention period are deleted.
"""

from __future__ import annotations

import gzip
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fisb_server.decode.uplink import scrub_service_status
from fisb_server.ingest import Metadata, RawUplink

_LOGGER = logging.getLogger(__name__)

FILE_PREFIX = "uplink-"
FILE_SUFFIX = ".txt.gz"
FLUSH_SECONDS = 10.0


def recording_name(t: float) -> str:
    return f"{FILE_PREFIX}{datetime.fromtimestamp(t, UTC):%Y%m%dT%H}Z{FILE_SUFFIX}"


class Recorder:
    def __init__(
        self,
        directory: str | Path,
        *,
        retention_days: int = 14,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.directory = Path(directory)
        self.retention_days = retention_days
        self._clock = clock
        self._fh: gzip.GzipFile | None = None
        self._name: str | None = None
        self._last_flush = 0.0
        self.lines_written = 0
        self.frames_scrubbed = 0

    @property
    def current_file(self) -> Path | None:
        return self.directory / self._name if self._name else None

    def _ensure_open(self, now: float) -> gzip.GzipFile:
        name = recording_name(now)
        if self._fh is not None and name == self._name:
            return self._fh
        self.close()
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / name
        self._fh = gzip.open(path, "ab")  # noqa: SIM115 - kept open across writes, closed in close()
        self._name = name
        self._last_flush = now
        _LOGGER.info("recording to %s", path)
        return self._fh

    def write_uplink(self, uplink: RawUplink) -> None:
        now = self._clock()
        payload, scrubbed = scrub_service_status(uplink.payload)
        self.frames_scrubbed += scrubbed
        line = uplink.to_line(payload)
        if "t" not in uplink.fields:
            line += f"t={now:.3f};"
        self._write(line, now)

    def write_metadata(self, meta: Metadata) -> None:
        now = self._clock()
        self._write("!" + "".join(f"{k}={v};" for k, v in meta.fields.items()), now)

    def _write(self, line: str, now: float) -> None:
        fh = self._ensure_open(now)
        fh.write(line.encode("ascii") + b"\n")
        self.lines_written += 1
        if now - self._last_flush >= FLUSH_SECONDS:
            fh.flush()
            self._last_flush = now

    def flush(self) -> None:
        if self._fh is not None:
            self._fh.flush()
            self._last_flush = self._clock()

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
            self._name = None

    def prune(self) -> list[Path]:
        """Delete recordings older than the retention period. Returns what was deleted."""
        if not self.directory.is_dir():
            return []
        cutoff = datetime.fromtimestamp(self._clock(), UTC) - timedelta(days=self.retention_days)
        removed = []
        for path in sorted(self.directory.glob(f"{FILE_PREFIX}*{FILE_SUFFIX}")):
            stamp = path.name[len(FILE_PREFIX) : -len(FILE_SUFFIX)]
            try:
                hour = datetime.strptime(stamp, "%Y%m%dT%HZ").replace(tzinfo=UTC)
            except ValueError:
                continue
            if hour + timedelta(hours=1) < cutoff and path.name != self._name:
                path.unlink(missing_ok=True)
                removed.append(path)
        if removed:
            _LOGGER.info("deleted %d recordings older than %d days", len(removed), self.retention_days)
        return removed
