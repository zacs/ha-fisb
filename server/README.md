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
| `fisb rfcheck` | Measures what reaches the dongle at several gains: overload, noise, and FIS-B uplink bursts, decodable or not. Stop `fisb run` first. See [When nothing is received](#when-nothing-is-received). |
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

## When nothing is received

If the log shows `uplinks=0` minute after minute, check what reaches the dongle. Only one program
can have the dongle open, so stop the service, run the check, then start the service again:

```bash
docker compose stop fisb
```

```bash
docker compose run --rm fisb rfcheck
```

```bash
docker compose up -d
```

The check takes about half a minute. It reads 3 seconds of raw samples at each gain, from 0 dB to
the maximum in steps of about 10 dB, plus auto and your configured gain, and prints a row for
each. It tunes the dongle the way dump978-fa does (978 MHz, 2.083333 MS/s, 3 MHz bandwidth) and
selects it by serial. The samples are analysed in memory and discarded; nothing is written.

| Column | Meaning |
|---|---|
| `gain` | Tuner gain in dB, snapped to the nearest value the tuner offers. |
| `noise` | Median power in dBFS (0 dBFS is a full-scale signal). It rises with gain. Once it rises dB for dB, the noise is the antenna's or the dongle's own, and more gain only brings overload closer. |
| `clipped` | Share of samples at either end of the 8-bit range. Above 0.1% is overload. |
| `tone` | The strongest steady narrow signal, in dB over the noise floor of the averaged spectrum (2 kHz bins, as a waterfall shows it). |
| `uplink-length bursts` | Bursts 3 to 6.5 ms long (an uplink lasts 4.27 ms) and the best signal-to-noise ratio among them. *FIS-B timing* means they all fall near the start of each second, where ground stations send uplinks. Bursts down to about 3 dB below the noise are found: weaker than dump978-fa can decode, so "weak" and "nothing at all" can be told apart. |
| `other bursts` | Bursts of any other length. |

Below the table, a few lines say what it means: which gains overload, whether FIS-B uplinks reach
the dongle and at what strength, and which gain to try. Bursts at gains that clip are left out of
that reading, because overload (and on auto, the tuner's AGC reacting to it) can make them. Options:

- `--gain 20.7,33.8,auto`: only these gains. `max` is the tuner's highest.
- `--seconds 10`: listen longer at each gain.
- `--freq 162.55`: tune somewhere else, to compare with a signal you know you receive. Bursts are
  only judged at 978 MHz.
- `--serial 00001003`: another dongle than the configured one.

### Lines in the log that look alarming but aren't

- **Other dongles' tuners, `usb_claim_interface error -6`, `Detached kernel driver`.** While it
  looks for your serial, SoapyRTLSDR reads the tuner type of every RTL-SDR on the host. Busy ones
  print error -6; one claimed by the host's DVB driver is detached and reattached. It then opens
  only the dongle with your serial. `Detached kernel driver` does mean the DVB driver isn't
  blacklisted on the host for that dongle.
- **`[R82XX] PLL not locked!` after `Exact sample rate`.** dump978-fa sets the sample rate before
  the frequency, and librtlsdr retunes the not-yet-tuned R820T at that step, to a frequency it
  can't lock. The next call tunes 978 MHz. `fisb rfcheck` checks that the tuner locks at 978 MHz.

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
