from __future__ import annotations

import ctypes
import math
import re
from collections.abc import Sequence
from typing import Any

import numpy as np
import pytest

from fisb_server import cli
from fisb_server import rfcheck as rc

RATE = rc.SAMPLE_RATE
R820T_GAINS = [0, 9, 14, 27, 37, 77, 87, 125, 144, 157, 166, 197, 207, 229, 254, 280, 297, 328, 338, 364, 372, 386, 402,
               421, 434, 439, 445, 480, 496]  # fmt: skip
E4000_GAINS = [-10, 15, 40, 65, 90, 115, 140, 165, 190, 215, 240, 290, 340, 420]
UPLINK_S = 4.27e-3


def synth(
    seconds: float,
    *,
    noise_dbfs: float = -30.0,
    uplinks: Sequence[float] = (),
    uplink_snr_db: float = 10.0,
    shorts: Sequence[float] = (),
    tone: tuple[float, float] | None = None,
    seed: int = 1,
) -> bytes:
    """Unsigned 8-bit I/Q like an RTL-SDR's: noise plus constant-envelope bursts and an optional tone."""
    rng = np.random.default_rng(seed)
    n = round(seconds * RATE)
    noise = 10 ** (noise_dbfs / 10)
    iq = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * math.sqrt(noise / 2)
    t = np.arange(n) / RATE

    def add(start: float, length: float, snr_db: float) -> None:
        i0, i1 = round(start * RATE), round((start + length) * RATE)
        iq[i0:i1] += math.sqrt(noise * 10 ** (snr_db / 10)) * np.exp(2j * np.pi * 312e3 * t[i0:i1])

    for start in uplinks:
        add(start, UPLINK_S, uplink_snr_db)
    for start in shorts:
        add(start, 0.4e-3, 15.0)
    if tone is not None:
        iq += math.sqrt(noise * 10 ** (tone[1] / 10)) * np.exp(2j * np.pi * tone[0] * t)
    out = np.empty(2 * n, dtype=np.uint8)
    out[0::2] = np.clip(np.round(iq.real * 127.5 + 127.5), 0, 255)
    out[1::2] = np.clip(np.round(iq.imag * 127.5 + 127.5), 0, 255)
    return out.tobytes()


# Two or three uplinks per second, all early in the second, as in the tg30 capture.
FISB_TIMES = [0.06, 0.11, 1.08, 1.15, 1.17, 2.05, 2.13]


# ---------------------------------------------------------------- analysis


def test_noise_only() -> None:
    a = rc.analyse(synth(3), RATE)
    assert a.noise_dbfs == pytest.approx(-30, abs=0.3)
    assert a.clipped == 0
    assert a.uplinks == ()
    assert a.other_bursts == 0
    assert not a.fisb_timing
    assert a.best_snr_db is None
    assert a.tone_db < 3
    assert a.seconds == pytest.approx(3, abs=0.01)


@pytest.mark.parametrize("snr", [12.0, 0.0, -3.0])
def test_uplinks_found_down_to_below_the_noise(snr: float) -> None:
    a = rc.analyse(synth(3, uplinks=FISB_TIMES, uplink_snr_db=snr), RATE)
    assert len(a.uplinks) == len(FISB_TIMES)
    assert a.other_bursts == 0
    assert a.fisb_timing
    for burst, start in zip(a.uplinks, FISB_TIMES, strict=True):
        assert burst.duration_ms == pytest.approx(4.27, abs=0.35)
        assert burst.snr_db == pytest.approx(snr, abs=0.6)
        assert burst.start_s == pytest.approx(start, abs=0.5e-3)


def test_uplink_length_bursts_spread_over_the_second_are_not_fisb() -> None:
    a = rc.analyse(synth(3, uplinks=[0.1, 0.45, 0.8, 1.1, 1.45, 2.8]), RATE)
    assert len(a.uplinks) == 6
    assert not a.fisb_timing


def test_too_few_uplinks_for_timing() -> None:
    a = rc.analyse(synth(3, uplinks=[0.1, 1.1]), RATE)
    assert len(a.uplinks) == 2
    assert not a.fisb_timing


def test_fisb_timing_wraps_around_the_second() -> None:
    a = rc.analyse(synth(3, uplinks=[0.95, 1.02, 1.97, 2.03]), RATE)
    assert a.fisb_timing


def test_short_bursts_are_not_uplinks() -> None:
    starts = [0.2 + 0.13 * k for k in range(20)]
    a = rc.analyse(synth(3, shorts=starts), RATE)
    assert a.uplinks == ()
    assert a.other_bursts == 20


def test_clipping() -> None:
    a = rc.analyse(synth(1, noise_dbfs=-3), RATE)
    assert a.clipped > 0.01


def test_tone() -> None:
    a = rc.analyse(synth(2, tone=(200e3, 10.0)), RATE)
    assert a.tone_offset_hz == pytest.approx(200e3, abs=RATE / 1024)
    assert a.tone_db > 30  # a 2 kHz bin holds all of the tone and 1/1000 of the noise


def test_too_few_samples() -> None:
    with pytest.raises(ValueError, match="too few"):
        rc.analyse(bytes(100), RATE)


def test_silence() -> None:
    a = rc.analyse(bytes([128, 128]) * 50_000, RATE)
    assert a.noise_dbfs < -40
    assert a.uplinks == ()


# ---------------------------------------------------------------- gain plan


def test_sweep_plan_r820t() -> None:
    gains = [g / 10 for g in R820T_GAINS]
    assert rc.gain_plan("sweep", gains, "20.7") == ["0.0", "8.7", "19.7", "20.7", "29.7", "40.2", "49.6", "auto"]
    assert rc.gain_plan("sweep", gains, "max") == ["0.0", "8.7", "19.7", "29.7", "40.2", "49.6", "auto"]
    assert rc.gain_plan("sweep", gains, "auto") == ["0.0", "8.7", "19.7", "29.7", "40.2", "49.6", "auto"]


def test_sweep_plan_e4000() -> None:
    gains = [g / 10 for g in E4000_GAINS]
    assert rc.gain_plan("sweep", gains) == ["-1.0", "9.0", "19.0", "29.0", "42.0", "auto"]


def test_explicit_plan() -> None:
    gains = [g / 10 for g in R820T_GAINS]
    assert rc.gain_plan(" max, 20 ,auto", gains) == ["19.7", "49.6", "auto"]
    assert rc.gain_plan("33.8", gains) == ["33.8"]
    with pytest.raises(ValueError, match="'loud'"):
        rc.gain_plan("20,loud", gains)
    with pytest.raises(ValueError, match="no gains"):
        rc.gain_plan(" , ", gains)


# ---------------------------------------------------------------- the dongle, through a fake librtlsdr


class FakeLib:
    """Stands in for librtlsdr. Records calls; serves synthetic samples for the current gain."""

    def __init__(
        self,
        serials: Sequence[str | None],
        *,
        tuner: int = 5,
        gains: Sequence[int] = R820T_GAINS,
        open_result: int = 0,
        opened_serial: str | None = None,
        lock: bool = True,
        read_result: int = 0,
    ) -> None:
        self.serials = list(serials)
        self.tuner = tuner
        self.gains = list(gains)
        self.open_result = open_result
        self.opened_serial = opened_serial
        self.lock = lock
        self.read_result = read_result
        self.calls: list[tuple[Any, ...]] = []
        self.opened: int | None = None
        self.closed = 0
        self.freq = 0
        self.rate = 0
        self.manual = 0
        self.gain = 0
        self.stream = b""
        self.pos = 0

    # Device list and open
    def rtlsdr_get_device_count(self) -> int:
        return len(self.serials)

    def rtlsdr_get_device_usb_strings(self, index: int, m: Any, p: Any, s: Any) -> int:
        serial = self.serials[index]
        if serial is None:
            return -1
        s.value = serial.encode()
        return 0

    def rtlsdr_open(self, handle: Any, index: int) -> int:
        self.calls.append(("open", index))
        if self.open_result < 0:
            return self.open_result
        self.opened = index
        handle.contents.value = 0x1234
        return 0

    def rtlsdr_get_usb_strings(self, dev: Any, m: Any, p: Any, s: Any) -> int:
        assert self.opened is not None
        serial = self.opened_serial or self.serials[self.opened]
        s.value = (serial or "").encode()
        return 0

    def rtlsdr_close(self, dev: Any) -> int:
        self.closed += 1
        return 0

    def rtlsdr_get_tuner_type(self, dev: Any) -> int:
        return self.tuner

    def rtlsdr_get_tuner_gains(self, dev: Any, buf: Any) -> int:
        if buf is not None:
            for i, g in enumerate(self.gains):
                buf[i] = g
        return len(self.gains)

    # Tuning
    def rtlsdr_set_center_freq(self, dev: Any, freq: int) -> int:
        self.calls.append(("freq", freq))
        self.freq = freq if self.lock else 0
        return 0 if self.lock else -1

    def rtlsdr_get_center_freq(self, dev: Any) -> int:
        return self.freq

    def rtlsdr_set_freq_correction(self, dev: Any, ppm: int) -> int:
        self.calls.append(("ppm", ppm))
        return 0

    def rtlsdr_set_sample_rate(self, dev: Any, rate: int) -> int:
        self.calls.append(("rate", rate))
        self.rate = rate
        return 0

    def rtlsdr_get_sample_rate(self, dev: Any) -> int:
        return self.rate

    def rtlsdr_set_tuner_bandwidth(self, dev: Any, bw: int) -> int:
        self.calls.append(("bandwidth", bw))
        return 0

    def rtlsdr_set_tuner_gain_mode(self, dev: Any, manual: int) -> int:
        self.calls.append(("gain_mode", manual))
        self.manual = manual
        self._new_stream()
        return 0

    def rtlsdr_set_tuner_gain(self, dev: Any, gain: int) -> int:
        self.calls.append(("gain", gain))
        self.gain = gain
        self._new_stream()
        return 0

    def rtlsdr_reset_buffer(self, dev: Any) -> int:
        self.calls.append(("reset",))
        return 0

    def rtlsdr_read_sync(self, dev: Any, buf: Any, length: int, n_read: Any) -> int:
        if self.read_result < 0:
            return self.read_result
        chunk = self.stream[self.pos : self.pos + length]
        self.pos += len(chunk)
        ctypes.memmove(buf, chunk, len(chunk))
        n_read.contents.value = len(chunk)
        return 0

    # The signal the fake "hears"
    def signal(self, gain_db: float | None) -> bytes:
        """Default: noise rising with gain, FIS-B uplinks whose SNR improves up to 20 dB gain, clipping at max."""
        g = 10.0 if gain_db is None else gain_db
        if g >= 49:
            return synth(2.5, noise_dbfs=-2)
        snr = min(g, 20.0) / 4  # 0 dB gain: 0 dB; 20 dB gain and above: 5 dB
        times = [t + k for k in range(3) for t in (0.31, 0.36, 0.40)]
        return synth(2.5, noise_dbfs=-45 + g * 0.8, uplinks=times, uplink_snr_db=snr)

    def _new_stream(self) -> None:
        self.stream = self.signal(self.gain / 10 if self.manual else None)
        self.pos = 0


def test_opens_the_exact_serial_only() -> None:
    lib = FakeLib(["00001011", "0000097", "000009780", "00000978"])
    with rc.Dongle(lib, "00000978") as dongle:
        assert lib.opened == 3
        assert dongle.tuner == "Rafael Micro R820T"
        assert dongle.gains_db[0] == 0.0
        assert dongle.gains_db[-1] == 49.6
    assert lib.closed == 1


def test_no_dongles() -> None:
    with pytest.raises(rc.RtlSdrError, match="No RTL-SDR dongles found"):
        rc.Dongle(FakeLib([]), "00000978")


def test_serial_not_found_lists_what_is_there() -> None:
    lib = FakeLib(["00001011", None])
    expected = "no RTL-SDR has serial 00000978. Serials found: 00001011, (unreadable)"
    with pytest.raises(rc.RtlSdrError, match=re.escape(expected)):
        rc.Dongle(lib, "00000978")
    assert lib.opened is None


def test_duplicate_serials_are_refused() -> None:
    lib = FakeLib(["00000001", "00000001"])
    with pytest.raises(rc.RtlSdrError, match="rtl_eeprom"):
        rc.Dongle(lib, "00000001")
    assert lib.opened is None


def test_busy_dongle() -> None:
    with pytest.raises(rc.RtlSdrError, match="docker compose stop fisb"):
        rc.Dongle(FakeLib(["00000978"], open_result=rc.LIBUSB_ERROR_BUSY), "00000978")


def test_no_permission() -> None:
    with pytest.raises(rc.RtlSdrError, match="permission"):
        rc.Dongle(FakeLib(["00000978"], open_result=rc.LIBUSB_ERROR_ACCESS), "00000978")


def test_other_open_error() -> None:
    with pytest.raises(rc.RtlSdrError, match="librtlsdr error -1"):
        rc.Dongle(FakeLib(["00000978"], open_result=-1), "00000978")


def test_opened_device_must_have_the_serial() -> None:
    lib = FakeLib(["00000978"], opened_serial="00001011")
    with pytest.raises(rc.RtlSdrError, match="changed while opening"):
        rc.Dongle(lib, "00000978")
    assert lib.closed == 1


def test_tunes_like_dump978_with_frequency_first() -> None:
    lib = FakeLib(["00000978"])
    with rc.Dongle(lib, "00000978") as dongle:
        dongle.tune(rc.UAT_HZ, ppm=3)
        assert dongle.rate == rc.SAMPLE_RATE
    assert lib.calls[1:] == [
        ("freq", 978_000_000),
        ("ppm", 3),
        ("rate", 2_083_333),
        ("bandwidth", 3_000_000),
        ("reset",),
    ]


def test_unlocked_tuner() -> None:
    lib = FakeLib(["00000978"], lock=False)
    with rc.Dongle(lib, "00000978") as dongle, pytest.raises(rc.RtlSdrError, match=r"did not lock at 978\.000 MHz"):
        dongle.tune(rc.UAT_HZ)
    assert lib.closed == 1


def test_gain_is_snapped_to_the_tuner_table() -> None:
    lib = FakeLib(["00000978"])
    with rc.Dongle(lib, "00000978") as dongle:
        assert dongle.set_gain("20") == "19.7"
        assert lib.calls[-2:] == [("gain_mode", 1), ("gain", 197)]
        assert dongle.set_gain("auto") == "auto"
        assert lib.calls[-1] == ("gain_mode", 0)


def test_read_joins_blocks_and_trims() -> None:
    lib = FakeLib(["00000978"])
    with rc.Dongle(lib, "00000978") as dongle:
        dongle.set_gain("10")
        data = dongle.read(rc.READ_BLOCK + 1000)
        assert data == lib.stream[: rc.READ_BLOCK + 1000]
        assert lib.pos == 2 * rc.READ_BLOCK


def test_read_error() -> None:
    lib = FakeLib(["00000978"], read_result=-4)
    with rc.Dongle(lib, "00000978") as dongle, pytest.raises(rc.RtlSdrError, match="unplugged"):
        dongle.read(1000)


def test_dongle_that_sends_nothing() -> None:
    lib = FakeLib(["00000978"])
    with rc.Dongle(lib, "00000978") as dongle, pytest.raises(rc.RtlSdrError, match="no samples"):
        dongle.read(1000)  # no gain set, so the stream is empty


# ---------------------------------------------------------------- the whole check


def test_check_end_to_end() -> None:
    lib = FakeLib(["00001011", "00000978"])
    lines: list[str] = []
    results = rc.check("00000978", gain_request="0,20,max,auto", seconds=2.0, out=lines.append, lib=lib)
    text = "\n".join(lines)
    assert [r.gain for r in results] == ["0.0", "19.7", "49.6", "auto"]
    assert lib.calls[0] == ("open", 1)
    assert lib.closed == 1
    assert "Dongle 00000978 (Rafael Micro R820T) at 978.000 MHz" in text
    assert "in memory and discarded" in text
    assert rc.HEADER in lines
    by_gain = {r.gain: r.analysis for r in results}
    assert by_gain["49.6"].clipped > 0.01
    assert by_gain["19.7"].fisb_timing
    assert by_gain["19.7"].best_snr_db == pytest.approx(4.9, abs=0.7)
    assert "Overload: samples clip at gain 49.6." in text
    assert "FIS-B uplinks reach the dongle, at best" in text
    assert "The lowest gain that gets within 1 dB of that: 19.7." in text
    assert "That is weak" in text


def test_check_with_the_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    lib = FakeLib(["00000978"])
    monkeypatch.setattr(rc, "load_library", lambda: lib)
    monkeypatch.delenv("FISB_CONFIG", raising=False)
    monkeypatch.setenv("FISB_RECEIVER_SDR_SERIAL", "00000978")
    monkeypatch.setenv("FISB_RECEIVER_PPM", "2.4")
    assert cli.main(["rfcheck", "--gain", "20", "--seconds", "1"]) == 0
    out = capsys.readouterr().out
    assert "  19.7  " in out
    assert ("ppm", 2) in lib.calls


def test_cli_serial_option_and_errors(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(rc, "load_library", lambda: FakeLib(["00001011"]))
    monkeypatch.delenv("FISB_CONFIG", raising=False)
    monkeypatch.delenv("FISB_RECEIVER_SDR_SERIAL", raising=False)
    assert cli.main(["rfcheck"]) == 2
    assert "sdr_serial" in capsys.readouterr().err
    assert cli.main(["rfcheck", "--serial", "00000978"]) == 1
    assert "no RTL-SDR has serial 00000978" in capsys.readouterr().err
    assert cli.main(["rfcheck", "--serial", "00001011", "--gain", "loud"]) == 2
    assert "'loud'" in capsys.readouterr().err
    assert cli.main(["rfcheck", "--serial", "00001011", "--seconds", "0.1"]) == 2
    assert cli.main(["rfcheck", "--serial", "00001011", "--freq", "5000"]) == 2


def test_real_library_without_dongles() -> None:
    try:
        lib = rc.load_library()
    except rc.RtlSdrError:
        pytest.skip("librtlsdr is not installed here")
    if rc.list_serials(lib):
        pytest.skip("RTL-SDR dongles are connected")
    with pytest.raises(rc.RtlSdrError, match="No RTL-SDR dongles found"):
        rc.Dongle(lib, "00000978")


# ---------------------------------------------------------------- verdicts


def analysis(
    *,
    clipped: float = 0.0,
    uplinks: Sequence[tuple[float, float]] = (),
    tone_db: float = 2.0,
    tone_offset_hz: float = 0.0,
) -> rc.Analysis:
    return rc.Analysis(
        seconds=3.0,
        noise_dbfs=-30.0,
        clipped=clipped,
        tone_db=tone_db,
        tone_offset_hz=tone_offset_hz,
        uplinks=tuple(rc.Burst(start_s=s, duration_ms=4.3, snr_db=snr) for s, snr in uplinks),
        other_bursts=0,
    )


FISB_STRONG = [(0.05, 9.0), (1.06, 11.0), (2.07, 10.0)]
FISB_WEAK = [(0.05, 2.0), (1.06, 3.0), (2.07, 2.5)]
SPREAD = [(0.05, 9.0), (1.5, 9.0), (2.8, 9.0)]


def test_verdict_strong_uplinks() -> None:
    results = [rc.GainResult("19.7", analysis(uplinks=FISB_WEAK)), rc.GainResult("29.7", analysis(uplinks=FISB_STRONG))]
    text = "\n".join(rc.verdict(results, rc.UAT_HZ))
    assert "at best +11.0 dB over the noise. The lowest gain that gets within 1 dB of that: 29.7." in text
    assert "Try FISB_GAIN=29.7" in text
    assert "weak" not in text


def test_verdict_strong_uplinks_on_auto() -> None:
    text = "\n".join(rc.verdict([rc.GainResult("auto", analysis(uplinks=FISB_STRONG))], rc.UAT_HZ))
    assert "within 1 dB of that: auto." in text
    assert "FISB_GAIN" not in text


def test_verdict_prefers_the_lowest_gain_that_does_as_well() -> None:
    close = [(0.05, 10.4), (1.06, 9.0), (2.07, 9.5)]
    results = [
        rc.GainResult("8.7", analysis(uplinks=FISB_WEAK)),
        rc.GainResult("19.7", analysis(uplinks=close)),
        rc.GainResult("29.7", analysis(uplinks=FISB_STRONG)),
        rc.GainResult("40.2", analysis(uplinks=FISB_STRONG)),
    ]
    text = "\n".join(rc.verdict(results, rc.UAT_HZ))
    assert "at best +11.0 dB" in text
    assert "within 1 dB of that: 19.7." in text
    assert "Try FISB_GAIN=19.7." in text


def test_verdict_weak_uplinks() -> None:
    text = "\n".join(rc.verdict([rc.GainResult("40.2", analysis(uplinks=FISB_WEAK))], rc.UAT_HZ))
    assert "+3.0 dB over the noise" in text
    assert "That is weak" in text
    assert "More gain won't help" in text


def test_verdict_no_bursts() -> None:
    results = [rc.GainResult(g, analysis()) for g in ("0.0", "49.6", "auto")]
    text = "\n".join(rc.verdict(results, rc.UAT_HZ))
    assert "No FIS-B uplink bursts at any gain that doesn't clip" in text
    assert "left out" not in text
    assert "Overload" not in text
    assert "narrow signal" not in text


def test_verdict_ignores_bursts_at_gains_that_clip() -> None:
    # A real run (978 MHz, R820T): nothing at clean gains; auto overloads and shows bursts.
    results = [rc.GainResult(g, analysis()) for g in ("0.0", "19.7", "29.7", "40.2")]
    results.append(rc.GainResult("auto", analysis(clipped=0.006, uplinks=[(0.2, -5.3), (1.7, -6.0)])))
    text = "\n".join(rc.verdict(results, rc.UAT_HZ))
    assert "Overload: samples clip at gain auto." in text
    assert "No FIS-B uplink bursts at any gain that doesn't clip" in text
    assert "Bursts at gains that clip are left out" in text
    assert "not FIS-B timing" not in text


def test_verdict_when_every_gain_clips() -> None:
    results = [rc.GainResult(g, analysis(clipped=0.02, uplinks=SPREAD)) for g in ("40.2", "49.6")]
    text = "\n".join(rc.verdict(results, rc.UAT_HZ))
    assert "Every gain tried clips" in text
    assert "not FIS-B timing" not in text


def test_verdict_uplinks_only_when_clipping() -> None:
    results = [rc.GainResult("0.0", analysis()), rc.GainResult("49.6", analysis(clipped=0.02, uplinks=FISB_STRONG))]
    text = "\n".join(rc.verdict(results, rc.UAT_HZ))
    assert "Overload: samples clip at gain 49.6." in text
    assert "only at gains that clip" in text


def test_verdict_bursts_without_fisb_timing() -> None:
    text = "\n".join(rc.verdict([rc.GainResult("20.7", analysis(uplinks=SPREAD))], rc.UAT_HZ))
    assert "not FIS-B timing" in text


def test_verdict_mentions_a_strong_tone_at_978() -> None:
    results = [
        rc.GainResult("20.7", analysis(tone_db=35.0, tone_offset_hz=-250e3)),
        rc.GainResult("49.6", analysis(clipped=0.5, tone_db=60.0)),
    ]
    text = "\n".join(rc.verdict(results, rc.UAT_HZ))
    assert "35 dB over the noise floor at 977.750 MHz (gain 20.7)" in text
    assert "spur" in text


def test_verdict_at_another_frequency() -> None:
    text = "\n".join(rc.verdict([rc.GainResult("20.7", analysis(tone_db=40.0, tone_offset_hz=0.0))], 162_550_000))
    assert "only judged at 978 MHz" in text
    assert "40 dB over the noise floor at 162.550 MHz" in text
    assert "spur" not in text


def test_rows() -> None:
    assert rc.format_row(rc.GainResult("19.7", analysis(uplinks=FISB_STRONG))).split() == [
        "19.7", "-30.0", "dBFS", "0.00%", "2", "dB", "3,", "best", "+11.0", "dB,", "FIS-B", "timing", "0",
    ]  # fmt: skip
    assert "not FIS-B timing" in rc.format_row(rc.GainResult("19.7", analysis(uplinks=SPREAD)))
    assert "2, best +9.0 dB  " in rc.format_row(rc.GainResult("19.7", analysis(uplinks=SPREAD[:2])))
    assert "none" in rc.format_row(rc.GainResult("0.0", analysis()))
