"""List connected RTL-SDR dongles and their serials (``fisb probe``)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Dongle:
    serial: str
    label: str


def parse_soapy_find(output: str) -> list[Dongle]:
    """Parse ``SoapySDRUtil --find=driver=rtlsdr`` output."""
    dongles: list[Dongle] = []
    current: dict[str, str] = {}
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("Found device"):
            if current:
                dongles.append(_dongle(current))
            current = {}
            continue
        key, sep, value = stripped.partition("=")
        if sep and current is not None:
            current[key.strip()] = value.strip()
    if current:
        dongles.append(_dongle(current))
    return [d for d in dongles if d.serial]


def _dongle(fields: dict[str, str]) -> Dongle:
    return Dongle(serial=fields.get("serial", ""), label=fields.get("label", ""))


def find_dongles(timeout: float = 30.0) -> tuple[list[Dongle], str]:
    """Run SoapySDRUtil and return the dongles found plus its raw output."""
    result = subprocess.run(
        ["SoapySDRUtil", "--find=driver=rtlsdr"],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    output = result.stdout + result.stderr
    return parse_soapy_find(output), output
