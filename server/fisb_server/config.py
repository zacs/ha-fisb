"""Server configuration: one YAML file, with every key overridable by environment variable.

The environment variable for ``section.key`` is ``FISB_SECTION_KEY`` (upper case), e.g.
``receiver.sdr_serial`` is ``FISB_RECEIVER_SDR_SERIAL`` and ``nowcast.rain_level`` is
``FISB_NOWCAST_RAIN_LEVEL``. The file is read from ``--config``, else ``$FISB_CONFIG``, else
``/config/config.yaml`` if it exists. Environment variables win over the file.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_type_hints

import yaml

DEFAULT_CONFIG_PATH = Path("/config/config.yaml")


class ConfigError(ValueError):
    """The configuration is invalid."""


@dataclass
class ReceiverConfig:
    mode: str = "internal"
    """internal: spawn dump978-fa on the dongle. external: read an existing dump978 raw port."""
    sdr_serial: str = ""
    """EEPROM serial of the 978 MHz dongle. Required in internal mode; never an index."""
    gain: str = "max"
    """max (dump978-fa default), auto (SDR AGC), or a gain in dB."""
    ppm: float = 0.0
    raw_bind: str = "127.0.0.1:30978"
    """Where the internal dump978-fa serves raw messages ([host:]port)."""
    external: str = "tcp://127.0.0.1:30978"
    """External mode: the dump978 raw port to read."""
    dump978_binary: str = "dump978-fa"
    watchdog_seconds: int = 900
    """Restart dump978-fa if no uplink arrives for this long (grows on repeated restarts)."""


@dataclass
class HomeConfig:
    latitude: float | None = None
    longitude: float | None = None
    elevation_m: float | None = None


@dataclass
class NowcastConfig:
    radius_km: float = 250.0
    rain_level: int = 1
    """Lowest NEXRAD level counted as precipitation: 1 (>= 5 dBZ) to 7 (>= 55 dBZ)."""


@dataclass
class RecordingConfig:
    enabled: bool = False
    dir: str = "/data/recordings"
    retention_days: int = 14


@dataclass
class StorageConfig:
    data_dir: str = "/data"


@dataclass
class LoggingConfig:
    level: str = "INFO"
    stats_interval_seconds: int = 60


@dataclass
class Config:
    receiver: ReceiverConfig = field(default_factory=ReceiverConfig)
    home: HomeConfig = field(default_factory=HomeConfig)
    nowcast: NowcastConfig = field(default_factory=NowcastConfig)
    recording: RecordingConfig = field(default_factory=RecordingConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)

    def external_host_port(self) -> tuple[str, int]:
        return parse_hostport(self.receiver.external.removeprefix("tcp://"), default_host="127.0.0.1")

    def raw_host_port(self) -> tuple[str, int]:
        """Where the ingest reads raw messages from, in either mode."""
        if self.receiver.mode == "external":
            return self.external_host_port()
        host, port = parse_hostport(self.receiver.raw_bind, default_host="127.0.0.1")
        if host in ("0.0.0.0", "::", ""):
            host = "127.0.0.1"
        return host, port


def parse_hostport(value: str, *, default_host: str) -> tuple[str, int]:
    value = value.strip().rstrip("/")
    host, sep, port = value.rpartition(":")
    if not sep:
        host, port = default_host, value
    try:
        port_num = int(port)
    except ValueError as err:
        raise ConfigError(f"bad port in {value!r}") from err
    if not 0 < port_num < 65536:
        raise ConfigError(f"port out of range in {value!r}")
    return (host or default_host), port_num


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _coerce(value: Any, type_hint: Any, name: str) -> Any:
    """Coerce a YAML or environment value to the field's declared type."""
    optional = type_hint in (float | None, int | None, str | None)
    if optional and (value is None or (isinstance(value, str) and value.strip() == "")):
        return None
    base = {float | None: float, int | None: int, str | None: str}.get(type_hint, type_hint)
    if base is bool:
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
        raise ConfigError(f"{name}: expected true/false, got {value!r}")
    if base is int:
        if isinstance(value, bool):
            raise ConfigError(f"{name}: expected an integer, got {value!r}")
        try:
            return int(str(value).strip())
        except ValueError as err:
            raise ConfigError(f"{name}: expected an integer, got {value!r}") from err
    if base is float:
        try:
            return float(str(value).strip())
        except ValueError as err:
            raise ConfigError(f"{name}: expected a number, got {value!r}") from err
    if base is str:
        if name == "receiver.sdr_serial" and not isinstance(value, str):
            raise ConfigError(
                'receiver.sdr_serial must be quoted in YAML (e.g. "00000978"); unquoted, '
                f"it was read as {value!r} and leading zeros may have been lost"
            )
        return str(value).strip()
    raise ConfigError(f"{name}: unsupported type")  # pragma: no cover


def _apply(section_obj: Any, section: str, values: Mapping[str, Any], origin: str) -> None:
    hints = get_type_hints(type(section_obj))
    known = {f.name for f in dataclasses.fields(section_obj)}
    for key, value in values.items():
        if key not in known:
            raise ConfigError(f"{origin}: unknown key {section}.{key}")
        setattr(section_obj, key, _coerce(value, hints[key], f"{section}.{key}"))


def load_config(path: str | os.PathLike[str] | None = None, env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    cfg = Config()
    if path is None:
        path = env.get("FISB_CONFIG") or (DEFAULT_CONFIG_PATH if DEFAULT_CONFIG_PATH.exists() else None)
    if path is not None:
        file_path = Path(path)
        if not file_path.is_file():
            raise ConfigError(f"config file {file_path} not found")
        data = yaml.safe_load(file_path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ConfigError(f"{file_path}: top level must be a mapping")
        for section, values in data.items():
            if not hasattr(cfg, section) or section.startswith("_"):
                raise ConfigError(f"{file_path}: unknown section {section!r}")
            if values is None:
                continue
            if not isinstance(values, dict):
                raise ConfigError(f"{file_path}: section {section!r} must be a mapping")
            _apply(getattr(cfg, section), section, values, str(file_path))
    for section_field in dataclasses.fields(cfg):
        section_obj = getattr(cfg, section_field.name)
        overrides = {}
        for f in dataclasses.fields(section_obj):
            var = f"FISB_{section_field.name}_{f.name}".upper()
            if var in env:
                overrides[f.name] = env[var]
        _apply(section_obj, section_field.name, overrides, "environment")
    validate(cfg)
    return cfg


def validate(cfg: Config) -> None:
    r = cfg.receiver
    if r.mode not in ("internal", "external"):
        raise ConfigError("receiver.mode must be 'internal' or 'external'")
    if r.mode == "internal" and not r.sdr_serial:
        raise ConfigError(
            "receiver.sdr_serial is required in internal mode: the dongle is always selected by "
            "its EEPROM serial, never by index (set FISB_RECEIVER_SDR_SERIAL)"
        )
    if r.sdr_serial and any(c in r.sdr_serial for c in ",= "):
        raise ConfigError("receiver.sdr_serial must not contain ',', '=' or spaces")
    gain = r.gain.strip().lower()
    if gain not in ("max", "auto"):
        try:
            g = float(gain)
        except ValueError as err:
            raise ConfigError("receiver.gain must be 'max', 'auto' or a number of dB") from err
        if not 0.0 <= g <= 60.0:
            raise ConfigError("receiver.gain must be between 0 and 60 dB")
    r.gain = gain
    parse_hostport(r.raw_bind, default_host="127.0.0.1")
    if r.mode == "external":
        if not r.external.startswith("tcp://"):
            raise ConfigError("receiver.external must look like tcp://host:port")
        cfg.external_host_port()
    if r.watchdog_seconds < 60:
        raise ConfigError("receiver.watchdog_seconds must be at least 60")
    h = cfg.home
    if (h.latitude is None) != (h.longitude is None):
        raise ConfigError("home.latitude and home.longitude must be set together")
    if h.latitude is not None and not -90.0 <= h.latitude <= 90.0:
        raise ConfigError("home.latitude out of range")
    if h.longitude is not None and not -180.0 <= h.longitude <= 180.0:
        raise ConfigError("home.longitude out of range")
    if not 1 <= cfg.nowcast.rain_level <= 7:
        raise ConfigError("nowcast.rain_level must be 1..7 (NEXRAD level, 1 = >=5 dBZ)")
    if cfg.nowcast.radius_km <= 0:
        raise ConfigError("nowcast.radius_km must be positive")
    if cfg.recording.retention_days < 1:
        raise ConfigError("recording.retention_days must be at least 1")
    if cfg.logging.stats_interval_seconds < 10:
        raise ConfigError("logging.stats_interval_seconds must be at least 10")
    cfg.logging.level = cfg.logging.level.upper()
    if cfg.logging.level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise ConfigError("logging.level must be DEBUG, INFO, WARNING or ERROR")


def redacted(cfg: Config) -> dict[str, Any]:
    """The config as a dict with home coordinates hidden, for logs and status output."""
    data = dataclasses.asdict(cfg)
    for key in ("latitude", "longitude", "elevation_m"):
        if data["home"][key] is not None:
            data["home"][key] = "**redacted**"
    return data
