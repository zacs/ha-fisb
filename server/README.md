# fisb-server

The server half of ha-fisb. It receives FIS-B ground uplinks (978 MHz UAT) from an RTL-SDR
through dump978-fa and, from milestone M1 on, will decode the weather products and serve a
forecast to Home Assistant. It makes no internet connections at runtime. **Not for flight use.**

Current milestone: **M0, reception proof.** The server receives, records and counts uplinks. It
doesn't decode products into a store yet and has no API.

## Commands

| Command | What it does |
|---|---|
| `fisb run` | Runs the service: supervises dump978-fa on the dongle chosen by serial (or reads an external dump978), drops aircraft downlinks unparsed, records uplinks if enabled, and logs reception statistics every minute. |
| `fisb survey FILE...` | Summarises recordings: ground stations, products, text record types, and radar frame times, cadence and extent. Add `--json` for JSON output. |
| `fisb probe` | Lists the RTL-SDR dongles and their serials (through SoapySDR). |
| `fisb healthcheck` | Used by the container health check: is the service loop alive? |

## Configuration

Settings come from a YAML file (`--config`, else `$FISB_CONFIG`, else `/config/config.yaml`),
and any key can be overridden by an environment variable named `FISB_<SECTION>_<KEY>`. See
[`config.example.yaml`](config.example.yaml) for every key.

| Variable | Default | Meaning |
|---|---|---|
| `FISB_RECEIVER_MODE` | `internal` | `internal`: the container runs dump978-fa itself. `external`: read an existing dump978 raw port. |
| `FISB_RECEIVER_SDR_SERIAL` | none | EEPROM serial of the 978 MHz dongle. Required in internal mode. The dongle is never chosen by index. |
| `FISB_RECEIVER_GAIN` | `max` | `max`, `auto`, or a gain in dB. |
| `FISB_RECEIVER_PPM` | `0` | Frequency correction. |
| `FISB_RECEIVER_EXTERNAL` | `tcp://127.0.0.1:30978` | External mode: the raw port to read. |
| `FISB_NOWCAST_RAIN_LEVEL` | `1` | Lowest NEXRAD level that counts as precipitation (1 = 5 dBZ and up, … 7 = 55 dBZ and up). Used from M2. |
| `FISB_RECORDING_ENABLED` | `false` | Write hourly gzip recordings of uplinks to `FISB_RECORDING_DIR`. |
| `FISB_RECORDING_RETENTION_DAYS` | `14` | Delete recordings older than this. |
| `FISB_LOGGING_LEVEL` | `INFO` | Log level. |

Home coordinates (`home.latitude`, `home.longitude`) live in your own config or `.env`, never
in this repository. They are hidden in the logged configuration.

## What a recording contains

Recordings hold `+` (ground uplink) lines and the `!` header line from dump978-fa. `-` lines
(aircraft downlinks) are dropped before parsing and never written. Uplink information frames of
type 15 (service status, which lists the addresses of aircraft being served) are zeroed before
writing. Nothing else is changed.

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[test]' ruff
pytest
ruff check .
python ../tools/check_offline.py
```
