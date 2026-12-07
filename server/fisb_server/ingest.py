"""Reading dump978 raw output.

dump978-fa writes one message per line: ``+<hex>;...`` for ground uplinks, ``-<hex>;...`` for
aircraft downlinks, and ``!key=value;...`` for metadata. Downlinks are aircraft data and out of
scope: :func:`parse_line` recognises them by their first character and returns
:data:`DOWNLINK` without parsing or keeping any of the line.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import gzip
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from fisb_server.decode.uplink import UPLINK_LENGTH

_LOGGER = logging.getLogger(__name__)

MAX_LINE = 4096


class LineKind(enum.Enum):
    DOWNLINK = "downlink"
    MALFORMED = "malformed"


DOWNLINK = LineKind.DOWNLINK
MALFORMED = LineKind.MALFORMED


@dataclass(frozen=True, slots=True)
class RawUplink:
    payload: bytes
    """The 432-byte uplink, after FEC."""
    fields: dict[str, str]
    """Trailing key=value fields from dump978 (rs, rssi, t, rt, ...)."""

    @property
    def rs_errors(self) -> int | None:
        try:
            return int(self.fields["rs"])
        except (KeyError, ValueError):
            return None

    @property
    def rssi(self) -> float | None:
        try:
            return float(self.fields["rssi"])
        except (KeyError, ValueError):
            return None

    @property
    def rx_time(self) -> float | None:
        """dump978's receive timestamp (Unix seconds), if present."""
        try:
            return float(self.fields["t"])
        except (KeyError, ValueError):
            return None

    def to_line(self, payload: bytes | None = None) -> str:
        """Format as a dump978 raw line, optionally with a replacement payload."""
        body = (payload if payload is not None else self.payload).hex()
        trailer = "".join(f"{k}={v};" for k, v in self.fields.items())
        return f"+{body};{trailer}"


@dataclass(frozen=True, slots=True)
class Metadata:
    fields: dict[str, str]


def _parse_fields(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for part in text.split(";"):
        if not part:
            continue
        key, sep, value = part.partition("=")
        if sep and key:
            fields[key.strip()] = value.strip()
    return fields


def parse_line(line: str) -> RawUplink | Metadata | LineKind | None:
    """Classify and parse one line of dump978 raw output.

    Returns None for blank lines and comments (``#``), :data:`DOWNLINK` for aircraft
    messages, :data:`MALFORMED` for anything unusable.
    """
    if not line:
        return None
    first = line[0]
    if first == "-":
        return DOWNLINK
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if first == "!":
        return Metadata(_parse_fields(line[1:]))
    if first != "+":
        return MALFORMED
    body, _, trailer = line[1:].partition(";")
    if len(body) != UPLINK_LENGTH * 2:
        return MALFORMED
    try:
        payload = bytes.fromhex(body)
    except ValueError:
        return MALFORMED
    return RawUplink(payload=payload, fields=_parse_fields(trailer))


def file_lines(paths: Iterable[str | Path]) -> Iterator[str]:
    """Lines from recordings or captures, plain or gzip, in the order given.

    A gzip file cut short (the service was killed mid-write) yields what it holds up to the
    cut, with a warning, and reading goes on with the next file.
    """
    for name in paths:
        path = Path(name)
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="ascii", errors="replace") as fh:
            try:
                yield from fh
            except (EOFError, gzip.BadGzipFile) as err:
                _LOGGER.warning("%s is truncated or damaged (%s); using the part before it", path, err)


async def tcp_lines(
    host: str,
    port: int,
    stop: asyncio.Event,
    *,
    on_connect: Callable[[bool], None] | None = None,
    min_backoff: float = 1.0,
    max_backoff: float = 30.0,
) -> AsyncIterator[str]:
    """Lines from a dump978 raw port, reconnecting with backoff until ``stop`` is set."""
    backoff = min_backoff
    while not stop.is_set():
        try:
            reader, writer = await asyncio.open_connection(host, port, limit=MAX_LINE * 4)
        except OSError as err:
            _LOGGER.debug("raw port %s:%s not reachable: %s", host, port, err)
            await _sleep_or_stop(stop, backoff)
            backoff = min(backoff * 2, max_backoff)
            continue
        _LOGGER.info("connected to dump978 raw port %s:%s", host, port)
        if on_connect:
            on_connect(True)
        connected_at = time.monotonic()
        try:
            while not stop.is_set():
                read = asyncio.ensure_future(reader.readline())
                stopper = asyncio.ensure_future(stop.wait())
                done, _ = await asyncio.wait({read, stopper}, return_when=asyncio.FIRST_COMPLETED)
                if read not in done:
                    read.cancel()
                    break
                stopper.cancel()
                try:
                    raw = read.result()
                except (ValueError, asyncio.LimitOverrunError):
                    _LOGGER.warning("overlong line from raw port; reconnecting")
                    break
                if not raw:
                    _LOGGER.warning("dump978 raw port %s:%s closed", host, port)
                    break
                yield raw.decode("ascii", errors="replace")
        except (ConnectionError, OSError) as err:
            _LOGGER.warning("raw port connection lost: %s", err)
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()
            if on_connect:
                on_connect(False)
        if time.monotonic() - connected_at > 60:
            backoff = min_backoff
        await _sleep_or_stop(stop, backoff)
        backoff = min(backoff * 2, max_backoff)


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)
