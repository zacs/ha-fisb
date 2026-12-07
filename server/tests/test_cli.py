from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from fisb_server import cli
from fisb_server.probe import Dongle, parse_soapy_find

from helpers import TG30

SOAPY_OUTPUT = """######################################################
##     Soapy SDR -- the SDR abstraction library     ##
######################################################

Found device 0
  driver = rtlsdr
  label = Generic RTL2832U OEM :: 00000978
  manufacturer = Realtek
  product = RTL2838UHIDIR
  serial = 00000978
  tuner = Rafael Micro R820T

Found device 1
  driver = rtlsdr
  label = Generic RTL2832U OEM :: 00000162
  serial = 00000162
  tuner = Rafael Micro R820T
"""


def test_parse_soapy_find() -> None:
    assert parse_soapy_find(SOAPY_OUTPUT) == [
        Dongle("00000978", "Generic RTL2832U OEM :: 00000978"),
        Dongle("00000162", "Generic RTL2832U OEM :: 00000162"),
    ]
    assert parse_soapy_find("No devices found!\n") == []


def test_probe_lists_serials(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("fisb_server.probe.find_dongles", lambda: (parse_soapy_find(SOAPY_OUTPUT), SOAPY_OUTPUT))
    assert cli.main(["probe"]) == 0
    out = capsys.readouterr().out
    assert "'00000978'" in out and "'00000162'" in out
    assert "WARNING" not in out


def test_probe_warns_about_duplicate_serials(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dupes = [Dongle("00000001", "a"), Dongle("00000001", "b")]
    monkeypatch.setattr("fisb_server.probe.find_dongles", lambda: (dupes, ""))
    assert cli.main(["probe"]) == 0
    assert "rtl_eeprom" in capsys.readouterr().out


def test_probe_without_dongles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("fisb_server.probe.find_dongles", lambda: ([], "No devices found!"))
    assert cli.main(["probe"]) == 1


def test_survey_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["survey", str(TG30)]) == 0
    assert "Uplinks: 963" in capsys.readouterr().out
    assert cli.main(["survey", "--json", str(TG30)]) == 0
    assert json.loads(capsys.readouterr().out)["uplinks"] == 963


def test_healthcheck(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FISB_RECEIVER_SDR_SERIAL", "00000978")
    monkeypatch.setenv("FISB_STORAGE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("FISB_CONFIG", raising=False)
    assert cli.main(["healthcheck"]) == 1  # no status file yet
    status = tmp_path / "status.json"
    status.write_text("{}")
    assert cli.main(["healthcheck"]) == 0
    old = time.time() - 600
    os.utime(status, (old, old))
    assert cli.main(["healthcheck"]) == 1


def test_run_with_bad_config_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FISB_RECEIVER_SDR_SERIAL", raising=False)
    monkeypatch.delenv("FISB_CONFIG", raising=False)
    assert cli.main(["run", "--config", "/nonexistent/config.yaml"]) == 2
