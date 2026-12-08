"""Measure what reaches the dongle (``fisb rfcheck``).

For when dump978-fa decodes nothing. This reads a few seconds of raw samples straight from the
dongle at each of several gains and reports, for each gain:

* whether the samples clip (overload),
* the noise level,
* whether FIS-B ground-uplink bursts are present at all, even ones too weak to decode,
* the strongest steady narrow signal (a carrier or interference).

It opens the dongle through librtlsdr, the library under SoapyRTLSDR and so under dump978-fa, and
tunes it the way dump978-fa does: 978 MHz, 2.083333 MS/s, 3 MHz tuner bandwidth. It selects the
dongle by its exact serial, then checks the serial again on the opened device. The index it
passes to the open call is only librtlsdr's handle for that one call. It opens no other dongle.

The samples are analysed in memory and discarded. Nothing is written to disk: raw samples would
also hold aircraft transmissions, which this project never stores.

How bursts are found. Power is averaged over 0.1 ms windows, and the noise level is the median
window. A burst is a stretch whose 1 ms average is at least 1 dB above the noise. That is well
below the strength dump978-fa needs to decode anything, so "bursts but no decodes" and "no
bursts" can be told apart. A FIS-B ground uplink lasts 4.27 ms (4452 bits at 1.041667 Mbit/s),
and ground stations send uplinks only in the ground segment: 32 slots of about 5.5 ms at the
start of each second (see docs/fisb-notes.md). Bursts of uplink length that all fall within the
same quarter of a second, second after second, are reported as having FIS-B timing.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import itertools
import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

UAT_HZ = 978_000_000
SAMPLE_RATE = 2_083_333
"""What dump978-fa asks for (two samples per UAT bit)."""
BANDWIDTH_HZ = 3_000_000
"""dump978-fa's tuner bandwidth."""
SETTLE_S = 0.25
"""Samples discarded after each gain change."""
READ_BLOCK = 256 * 1024
"""Bytes per librtlsdr read: a multiple of the 512-byte USB packet."""

WINDOW_S = 1e-4
SMOOTH = 10
"""Bursts are found on 1 ms averages: SMOOTH windows of WINDOW_S."""
DETECT_DB = 1.0
UPLINK_MS = (3.0, 6.5)
"""Burst lengths counted as uplink-length. An uplink lasts 4.27 ms."""
GROUND_SEGMENT_S = 0.25
"""All uplinks fall in the first ~0.18 s of each second; this allows for dropped samples."""
MIN_UPLINKS = 3
"""Fewer uplink-length bursts than this can't show FIS-B timing."""
CLIP_WARN = 0.001
"""Fraction of 8-bit sample values at either end of the range that counts as clipping."""
WEAK_DB = 6.0
"""Rough estimate: uplinks below this signal-to-noise ratio decode rarely, if at all."""
TONE_DB = 20.0
"""A narrow signal this far over the noise floor (per 2 kHz, as a waterfall shows it) is mentioned."""

LIBUSB_ERROR_ACCESS = -3
LIBUSB_ERROR_BUSY = -6
TUNERS = {
    1: "Elonics E4000",
    2: "Fitipower FC0012",
    3: "Fitipower FC0013",
    4: "FCI FC2580",
    5: "Rafael Micro R820T",
    6: "Rafael Micro R828D",
}


class RtlSdrError(RuntimeError):
    """The dongle could not be opened, set up or read. The message says what to check."""


# ---------------------------------------------------------------- analysis


@dataclass(frozen=True, slots=True)
class Burst:
    start_s: float
    """From the start of the capture."""
    duration_ms: float
    snr_db: float
    """Burst power over noise power."""


@dataclass(frozen=True, slots=True)
class Analysis:
    seconds: float
    noise_dbfs: float
    """Median power of 0.1 ms windows. 0 dBFS is a full-scale signal."""
    clipped: float
    """Fraction of 8-bit I/Q values at 0 or 255."""
    tone_db: float
    """Strongest narrow signal over the noise floor of the averaged spectrum (2 kHz bins)."""
    tone_offset_hz: float
    uplinks: tuple[Burst, ...]
    """Bursts of uplink length (3 to 6.5 ms)."""
    other_bursts: int

    @property
    def fisb_timing(self) -> bool:
        """Enough uplink-length bursts, all in the same quarter of each second."""
        if len(self.uplinks) < MIN_UPLINKS:
            return False
        return _arc([b.start_s % 1.0 for b in self.uplinks]) <= GROUND_SEGMENT_S

    @property
    def best_snr_db(self) -> float | None:
        return max((b.snr_db for b in self.uplinks), default=None)


def _arc(offsets: Sequence[float]) -> float:
    """Length of the shortest arc of the unit circle (one second) that holds every offset."""
    points = sorted(offsets)
    gaps = [b - a for a, b in itertools.pairwise(points)]
    gaps.append(points[0] + 1.0 - points[-1])
    return 1.0 - max(gaps)


def _runs(mask: np.ndarray) -> Iterator[tuple[int, int]]:
    """(start, stop) of each run of True values."""
    edges = np.flatnonzero(np.diff(np.concatenate(([0], mask.view(np.int8), [0]))))
    yield from zip(edges[0::2].tolist(), edges[1::2].tolist(), strict=True)


def analyse(raw: bytes, rate: float) -> Analysis:
    """Analyse interleaved unsigned 8-bit I/Q samples (librtlsdr's format)."""
    u8 = np.frombuffer(raw, dtype=np.uint8)
    width = max(1, round(rate * WINDOW_S))
    count = u8.size // 2 // width
    if count < 2 * SMOOTH:
        raise ValueError("too few samples to analyse")
    clipped = np.count_nonzero((u8 == 0) | (u8 == 255)) / u8.size

    iq = ((u8[: 2 * count * width].astype(np.float32) - 127.5) / np.float32(127.5)).view(np.complex64)
    iq -= iq.mean()
    power = iq.real * iq.real + iq.imag * iq.imag
    windows = power.reshape(count, width).mean(axis=1, dtype=np.float64)
    noise = float(np.median(windows))
    window_s = width / rate

    uplinks: list[Burst] = []
    other = 0
    if noise > 0:
        smooth = np.convolve(windows, np.ones(SMOOTH) / SMOOTH, mode="valid")
        for start, stop in _runs(smooth > noise * 10 ** (DETECT_DB / 10)):
            # The run's windows plus the ones its 1 ms averages reached into. The burst is the
            # windows above half the peak signal power.
            lo, hi = start, min(count, stop + SMOOTH - 1)
            signal = float(smooth[start:stop].max()) - noise
            span = windows[lo:hi]
            inside = span > noise + signal / 2
            n_inside = int(np.count_nonzero(inside))
            burst = Burst(
                start_s=(lo + int(np.argmax(inside))) * window_s,
                duration_ms=n_inside * window_s * 1000,
                snr_db=10 * math.log10(max(float(span[inside].mean()) - noise, 1e-12) / noise),
            )
            if UPLINK_MS[0] <= burst.duration_ms <= UPLINK_MS[1]:
                uplinks.append(burst)
            else:
                other += 1

    tone_db, tone_offset = _strongest_tone(iq, rate)
    return Analysis(
        seconds=count * window_s,
        noise_dbfs=10 * math.log10(noise) if noise > 0 else -math.inf,
        clipped=float(clipped),
        tone_db=tone_db,
        tone_offset_hz=tone_offset,
        uplinks=tuple(uplinks),
        other_bursts=other,
    )


def _strongest_tone(iq: np.ndarray, rate: float, nfft: int = 1024, max_segments: int = 2048) -> tuple[float, float]:
    """Averaged spectrum: the strongest bin over the median bin, and its offset from the centre."""
    segments = min(iq.size // nfft, max_segments)
    if segments == 0:
        return 0.0, 0.0
    blocks = iq[: segments * nfft].reshape(segments, nfft) * np.hanning(nfft).astype(np.float32)
    psd = np.fft.fftshift((np.abs(np.fft.fft(blocks, axis=1)) ** 2).mean(axis=0))
    freqs = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    keep = np.abs(freqs) <= 0.4 * rate  # the dongle's filter rolls off at the edges
    psd, freqs = psd[keep], freqs[keep]
    median = float(np.median(psd))
    if median <= 0:
        return 0.0, 0.0
    k = int(np.argmax(psd))
    return 10 * math.log10(float(psd[k]) / median), float(freqs[k])


# ---------------------------------------------------------------- librtlsdr


def load_library() -> Any:
    """librtlsdr through ctypes. Debian names it librtlsdr.so.0, Ubuntu 24.04 librtlsdr.so.2."""
    for name in ("librtlsdr.so.0", "librtlsdr.so.2", ctypes.util.find_library("rtlsdr")):
        if not name:
            continue
        try:
            lib = ctypes.CDLL(name)
        except OSError:
            continue
        _declare(lib)
        return lib
    raise RtlSdrError("librtlsdr is not installed (the server image has it)")


def _declare(lib: Any) -> None:
    c = ctypes
    dev = c.c_void_p
    signatures: dict[str, tuple[Any, list[Any]]] = {
        "rtlsdr_get_device_count": (c.c_uint32, []),
        "rtlsdr_get_device_usb_strings": (c.c_int, [c.c_uint32, c.c_char_p, c.c_char_p, c.c_char_p]),
        "rtlsdr_open": (c.c_int, [c.POINTER(c.c_void_p), c.c_uint32]),
        "rtlsdr_close": (c.c_int, [dev]),
        "rtlsdr_get_usb_strings": (c.c_int, [dev, c.c_char_p, c.c_char_p, c.c_char_p]),
        "rtlsdr_get_tuner_type": (c.c_int, [dev]),
        "rtlsdr_get_tuner_gains": (c.c_int, [dev, c.POINTER(c.c_int)]),
        "rtlsdr_set_center_freq": (c.c_int, [dev, c.c_uint32]),
        "rtlsdr_get_center_freq": (c.c_uint32, [dev]),
        "rtlsdr_set_freq_correction": (c.c_int, [dev, c.c_int]),
        "rtlsdr_set_sample_rate": (c.c_int, [dev, c.c_uint32]),
        "rtlsdr_get_sample_rate": (c.c_uint32, [dev]),
        "rtlsdr_set_tuner_bandwidth": (c.c_int, [dev, c.c_uint32]),
        "rtlsdr_set_tuner_gain_mode": (c.c_int, [dev, c.c_int]),
        "rtlsdr_set_tuner_gain": (c.c_int, [dev, c.c_int]),
        "rtlsdr_reset_buffer": (c.c_int, [dev]),
        "rtlsdr_read_sync": (c.c_int, [dev, c.c_void_p, c.c_int, c.POINTER(c.c_int)]),
    }
    for name, (restype, argtypes) in signatures.items():
        fn = getattr(lib, name)
        fn.restype = restype
        fn.argtypes = argtypes


def list_serials(lib: Any) -> list[str | None]:
    """Serial of each connected RTL-SDR, None where it can't be read. Opens nothing."""
    serials: list[str | None] = []
    for index in range(lib.rtlsdr_get_device_count()):
        buf = ctypes.create_string_buffer(256)
        ok = lib.rtlsdr_get_device_usb_strings(index, None, None, buf) == 0
        serials.append(buf.value.decode(errors="replace") if ok else None)
    return serials


class Dongle:
    """One RTL-SDR, opened by its exact serial."""

    def __init__(self, lib: Any, serial: str) -> None:
        self._lib = lib
        self._dev: ctypes.c_void_p | None = None
        self.serial = serial
        self.rate = SAMPLE_RATE

        serials = list_serials(lib)
        if not serials:
            raise RtlSdrError("No RTL-SDR dongles found. Is the USB bus passed to the container?")
        matches = [i for i, s in enumerate(serials) if s == serial]
        if not matches:
            found = ", ".join(s if s is not None else "(unreadable)" for s in serials)
            raise RtlSdrError(f"no RTL-SDR has serial {serial}. Serials found: {found}")
        if len(matches) > 1:
            raise RtlSdrError(
                f"{len(matches)} dongles have serial {serial}, so it can't tell them apart. Give each a "
                "unique serial with rtl_eeprom -s (with only that dongle plugged in)."
            )

        handle = ctypes.c_void_p()
        result = lib.rtlsdr_open(ctypes.pointer(handle), matches[0])
        if result < 0:
            if result == LIBUSB_ERROR_BUSY:
                raise RtlSdrError(
                    f"the dongle with serial {serial} is in use. Stop fisb first (docker compose stop fisb), "
                    "or whichever other program holds it."
                )
            if result == LIBUSB_ERROR_ACCESS:
                raise RtlSdrError(f"no permission to open the dongle with serial {serial}")
            raise RtlSdrError(f"could not open the dongle with serial {serial} (librtlsdr error {result})")
        self._dev = handle
        try:
            buf = ctypes.create_string_buffer(256)
            lib.rtlsdr_get_usb_strings(self._dev, None, None, buf)
            if buf.value.decode(errors="replace") != serial:
                raise RtlSdrError("the USB devices changed while opening the dongle; run it again")
            self.tuner = TUNERS.get(lib.rtlsdr_get_tuner_type(self._dev), "unknown tuner")
            count = lib.rtlsdr_get_tuner_gains(self._dev, None)
            gains = (ctypes.c_int * max(count, 0))()
            if count > 0:
                lib.rtlsdr_get_tuner_gains(self._dev, gains)
            self.gains_db = sorted({g / 10 for g in gains})
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Dongle:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._dev is not None:
            self._lib.rtlsdr_close(self._dev)
            self._dev = None

    def tune(self, freq_hz: int, ppm: int = 0) -> None:
        """Tune as dump978-fa does. The frequency is set first: the sample-rate and bandwidth calls
        retune to it, so an untuned tuner never prints a misleading "PLL not locked"."""
        lib, dev = self._lib, self._dev
        lib.rtlsdr_set_center_freq(dev, freq_hz)
        if ppm:
            lib.rtlsdr_set_freq_correction(dev, ppm)
        lib.rtlsdr_set_sample_rate(dev, SAMPLE_RATE)
        lib.rtlsdr_set_tuner_bandwidth(dev, BANDWIDTH_HZ)
        # librtlsdr records the frequency only when the tuner's PLL locked.
        if lib.rtlsdr_get_center_freq(dev) != freq_hz:
            raise RtlSdrError(f"the tuner did not lock at {freq_hz / 1e6:.3f} MHz")
        self.rate = lib.rtlsdr_get_sample_rate(dev) or SAMPLE_RATE
        lib.rtlsdr_reset_buffer(dev)

    def set_gain(self, gain: str) -> str:
        """Set 'auto' (the tuner's AGC) or a gain in dB, snapped to the nearest the tuner has."""
        lib, dev = self._lib, self._dev
        if gain == "auto":
            lib.rtlsdr_set_tuner_gain_mode(dev, 0)
            return "auto"
        value = _nearest(self.gains_db, float(gain)) if self.gains_db else float(gain)
        lib.rtlsdr_set_tuner_gain_mode(dev, 1)
        lib.rtlsdr_set_tuner_gain(dev, round(value * 10))
        return f"{value:.1f}"

    def read(self, nbytes: int) -> bytes:
        buf = (ctypes.c_ubyte * READ_BLOCK)()
        n_read = ctypes.c_int()
        out = bytearray()
        empty = 0
        while len(out) < nbytes:
            result = self._lib.rtlsdr_read_sync(self._dev, buf, READ_BLOCK, ctypes.pointer(n_read))
            if result < 0:
                raise RtlSdrError(f"reading samples failed (librtlsdr error {result}); was the dongle unplugged?")
            if n_read.value <= 0:
                empty += 1
                if empty > 10:
                    raise RtlSdrError("the dongle sends no samples")
                continue
            out += bytes(buf[: n_read.value])
        return bytes(out[:nbytes])


def _nearest(values: Sequence[float], target: float) -> float:
    return min(values, key=lambda v: (abs(v - target), v))


# ---------------------------------------------------------------- the check


def gain_plan(request: str, gains_db: Sequence[float], configured: str = "") -> list[str]:
    """Gains to try, as dB values (one decimal) and 'auto'.

    ``request`` is 'sweep' (about every 10 dB from 0 to the maximum, then auto, plus the
    configured gain) or a comma-separated list of dB values, 'max' and 'auto'.
    """
    top = max(gains_db) if gains_db else 49.6
    if request.strip().lower() == "sweep":
        items: list[str] = [str(t) for t in range(0, int(top), 10)] + ["max", "auto"]
        if configured:
            items.append(configured)
    else:
        items = [s.strip().lower() for s in request.split(",") if s.strip()]
        if not items:
            raise ValueError("no gains given")
    numeric: set[float] = set()
    auto = False
    for item in items:
        if item == "auto":
            auto = True
            continue
        try:
            value = top if item == "max" else float(item)
        except ValueError:
            raise ValueError(f"gain {item!r}: expected a number in dB, 'max' or 'auto'") from None
        numeric.add(_nearest(gains_db, value) if gains_db else value)
    return [f"{v:.1f}" for v in sorted(numeric)] + (["auto"] if auto else [])


@dataclass(frozen=True, slots=True)
class GainResult:
    gain: str
    analysis: Analysis


HEADER = f"{'gain':>6}  {'noise':>10}  {'clipped':>7}  {'tone':>5}  {'uplink-length bursts':<36}  other bursts"


def format_row(result: GainResult) -> str:
    a = result.analysis
    if a.uplinks:
        bursts = f"{len(a.uplinks)}, best {a.best_snr_db:+.1f} dB"
        if a.fisb_timing:
            bursts += ", FIS-B timing"
        elif len(a.uplinks) >= MIN_UPLINKS:
            bursts += ", not FIS-B timing"
    else:
        bursts = "none"
    noise = f"{a.noise_dbfs:6.1f} dBFS"
    return f"{result.gain:>6}  {noise}  {a.clipped:7.2%}  {a.tone_db:2.0f} dB  {bursts:<36}  {a.other_bursts}"


def verdict(results: Sequence[GainResult], freq_hz: int) -> list[str]:
    """Plain-language reading of the table."""
    lines: list[str] = []
    clipping = [r.gain for r in results if r.analysis.clipped >= CLIP_WARN]
    # Bursts are judged only at gains that don't clip: overload (and the AGC reacting to it on
    # auto) makes power steps that look like bursts.
    unclipped = [r for r in results if r.analysis.clipped < CLIP_WARN]
    if clipping:
        lines.append(
            f"Overload: samples clip at gain {', '.join(clipping)}. Stay well below that: a tuner overloaded by "
            "strong signals distorts before its samples clip."
        )
    if freq_hz != UAT_HZ:
        lines.append("Bursts are only judged at 978 MHz.")
    elif not unclipped:
        lines.append("Every gain tried clips, so bursts can't be judged. Try lower gains.")
    else:
        usable = [r for r in unclipped if r.analysis.fisb_timing]
        if usable:
            snr = max(r.analysis.best_snr_db or -math.inf for r in usable)
            # The lowest gain that does about as well: more gain only brings overload closer.
            best = next(r for r in usable if (r.analysis.best_snr_db or -math.inf) >= snr - 1.0)
            lines.append(
                f"FIS-B uplinks reach the dongle, at best {snr:+.1f} dB over the noise. The lowest gain that gets "
                f"within 1 dB of that: {best.gain}."
            )
            if snr < WEAK_DB:
                lines.append(
                    f"That is weak: below about {WEAK_DB:.0f} dB few or none decode. More gain won't help, "
                    "because it raises the noise as much as the signal. Less loss between the antenna and the "
                    "dongle at 978 MHz will (cable, splitter, filters), or an LNA ahead of them."
                )
            elif best.gain != "auto":
                lines.append(
                    f"Try FISB_GAIN={best.gain}. If dump978-fa still counts uplinks=0 at that gain, send this "
                    "output along with the fisb log."
                )
            else:
                lines.append("If dump978-fa still counts uplinks=0, send this output along with the fisb log.")
        elif any(r.analysis.fisb_timing for r in results):
            lines.append("FIS-B uplinks appear only at gains that clip. Lower the gain until clipping stops.")
        elif any(r.analysis.uplinks for r in unclipped):
            lines.append(
                "Some bursts have uplink length but not FIS-B timing: probably interference, not a ground station."
            )
        else:
            line = (
                "No FIS-B uplink bursts at any gain that doesn't clip, not even ones too weak to decode. Gain "
                "can't fix that: little or no 978 MHz signal reaches the dongle. Check the path from the antenna "
                "at 978 MHz (cable, splitter, filters, LNA) and whether a ground station is in range."
            )
            if any(r.analysis.uplinks or r.analysis.other_bursts for r in results):
                line += " Bursts at gains that clip are left out: overload can make them."
            lines.append(line)
    if unclipped:
        loudest = max(unclipped, key=lambda r: r.analysis.tone_db)
        a = loudest.analysis
        if freq_hz != UAT_HZ or a.tone_db >= TONE_DB:
            where = (freq_hz + a.tone_offset_hz) / 1e6
            line = f"Strongest narrow signal: {a.tone_db:.0f} dB over the noise floor at {where:.3f} MHz"
            line += f" (gain {loudest.gain})"
            if freq_hz == UAT_HZ:
                line += ": a carrier, local interference or the dongle's own spur."
            lines.append(line)
    return lines


def check(
    serial: str,
    *,
    gain_request: str = "sweep",
    configured_gain: str = "",
    seconds: float = 3.0,
    freq_hz: int = UAT_HZ,
    ppm: int = 0,
    out: Callable[[str], None] = print,
    lib: Any = None,
) -> list[GainResult]:
    """Run the check and print the table and verdict as it goes."""
    if lib is None:
        lib = load_library()
    results: list[GainResult] = []
    with Dongle(lib, serial) as dongle:
        plan = gain_plan(gain_request, dongle.gains_db, configured_gain)
        dongle.tune(freq_hz, ppm)
        out(
            f"Dongle {serial} ({dongle.tuner}) at {freq_hz / 1e6:.3f} MHz, {dongle.rate / 1e6:.6f} MS/s, "
            f"{seconds:g} s per gain. Samples are analysed in memory and discarded."
        )
        out("")
        out(HEADER)
        capture = 2 * round(seconds * dongle.rate)
        settle = 2 * round(SETTLE_S * dongle.rate)
        for gain in plan:
            label = dongle.set_gain(gain)
            dongle.read(settle)
            result = GainResult(label, analyse(dongle.read(capture), dongle.rate))
            results.append(result)
            out(format_row(result))
    out("")
    for line in verdict(results, freq_hz):
        out(line)
    return results
