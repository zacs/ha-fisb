from __future__ import annotations

from pathlib import Path

import pytest

from fisb_server.config import ConfigError, load_config, redacted

SERIAL = {"FISB_RECEIVER_SDR_SERIAL": "00000978"}


def test_defaults_with_serial() -> None:
    cfg = load_config(env=SERIAL)
    assert cfg.receiver.mode == "internal"
    assert cfg.receiver.sdr_serial == "00000978"
    assert cfg.receiver.gain == "max"
    assert cfg.nowcast.rain_level == 1
    assert cfg.recording.enabled is False
    assert cfg.raw_host_port() == ("127.0.0.1", 30978)


def test_internal_mode_requires_a_serial() -> None:
    with pytest.raises(ConfigError, match="never by index"):
        load_config(env={})


def test_environment_overrides_file(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text('receiver:\n  sdr_serial: "00000001"\n  gain: "40"\nnowcast:\n  rain_level: 3\n')
    cfg = load_config(path, env={"FISB_NOWCAST_RAIN_LEVEL": "2", "FISB_RECORDING_ENABLED": "true"})
    assert cfg.receiver.sdr_serial == "00000001"
    assert cfg.receiver.gain == "40"
    assert cfg.nowcast.rain_level == 2
    assert cfg.recording.enabled is True


def test_config_path_from_environment(tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    path.write_text("receiver:\n  mode: external\n  external: tcp://10.0.0.5:30978\n")
    cfg = load_config(env={"FISB_CONFIG": str(path)})
    assert cfg.raw_host_port() == ("10.0.0.5", 30978)


def test_unquoted_numeric_serial_in_yaml_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    # YAML reads 00000162 as the octal number 114; the serial would silently change.
    path.write_text("receiver:\n  sdr_serial: 00000162\n")
    with pytest.raises(ConfigError, match="quoted"):
        load_config(path, env={})


def test_unknown_keys_are_errors(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("receiver:\n  sdr_index: 0\n")
    with pytest.raises(ConfigError, match="unknown key"):
        load_config(path, env=SERIAL)
    path.write_text("radar:\n  x: 1\n")
    with pytest.raises(ConfigError, match="unknown section"):
        load_config(path, env=SERIAL)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"FISB_RECEIVER_SDR_SERIAL": "0,driver=x"}, "must not contain"),
        ({"FISB_RECEIVER_GAIN": "loud"}, "gain"),
        ({"FISB_RECEIVER_GAIN": "99"}, "between 0 and 60"),
        ({"FISB_NOWCAST_RAIN_LEVEL": "0"}, "rain_level"),
        ({"FISB_NOWCAST_RAIN_LEVEL": "8"}, "rain_level"),
        ({"FISB_NOWCAST_RAIN_LEVEL": "one"}, "integer"),
        ({"FISB_HOME_LATITUDE": "47.6"}, "together"),
        ({"FISB_HOME_LATITUDE": "95", "FISB_HOME_LONGITUDE": "0"}, "latitude"),
        ({"FISB_RECORDING_ENABLED": "maybe"}, "true/false"),
        ({"FISB_RECEIVER_MODE": "usb"}, "mode"),
        ({"FISB_RECEIVER_WATCHDOG_SECONDS": "5"}, "watchdog"),
        ({"FISB_LOGGING_LEVEL": "loud"}, "logging.level"),
    ],
)
def test_validation(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(env={**SERIAL, **env})


def test_gain_and_log_level_are_normalised() -> None:
    cfg = load_config(env={**SERIAL, "FISB_RECEIVER_GAIN": "AUTO", "FISB_LOGGING_LEVEL": "debug"})
    assert cfg.receiver.gain == "auto"
    assert cfg.logging.level == "DEBUG"


def test_external_mode_needs_no_serial() -> None:
    cfg = load_config(env={"FISB_RECEIVER_MODE": "external", "FISB_RECEIVER_EXTERNAL": "tcp://dump978:30978"})
    assert cfg.raw_host_port() == ("dump978", 30978)


def test_wildcard_raw_bind_is_read_on_loopback() -> None:
    cfg = load_config(env={**SERIAL, "FISB_RECEIVER_RAW_BIND": "0.0.0.0:31978"})
    assert cfg.raw_host_port() == ("127.0.0.1", 31978)


def test_redacted_hides_home() -> None:
    cfg = load_config(env={**SERIAL, "FISB_HOME_LATITUDE": "47.61", "FISB_HOME_LONGITUDE": "-122.33"})
    data = redacted(cfg)
    assert "47.61" not in str(data)
    assert "-122.33" not in str(data)
    assert cfg.home.latitude == 47.61
