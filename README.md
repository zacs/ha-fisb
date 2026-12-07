# ha-fisb

Weather for Home Assistant from FIS-B, the free weather broadcast that FAA ground stations send
to aircraft on 978 MHz. An RTL-SDR picks it up, and a local server turns it into a rain nowcast,
an hourly forecast and current conditions. Nothing connects to the internet at runtime.
**Not for flight use.**

**Status:** milestone M0 (reception proof) is ready to run. See [docs/plan.md](docs/plan.md) for
the design and milestones, and [docs/fisb-notes.md](docs/fisb-notes.md) for the FIS-B facts it
relies on and where each was checked.

| Path | What |
|---|---|
| [`server/`](server/) | The receiver and forecast server (Docker). M0: receive, record and count uplinks. |
| `custom_components/fisb_weather/` | The Home Assistant integration (from M5). |
| [`contrib/ha-noaa_weather_radio/`](contrib/ha-noaa_weather_radio/) | A patch that lets the NOAA weather radio container select its dongle by serial, so the two containers never swap dongles. |
| [`tools/check_offline.py`](tools/check_offline.py) | CI check: runtime code has no HTTP clients and no external URLs. |

## Running M0

M0 answers one question before any forecasting is built: which FIS-B ground stations does your
antenna hear, and with which products? You run it for a few hours and send back the recordings.

### Before you start

- A Linux host with Docker and Docker Compose, and an RTL-SDR with a 978 MHz antenna.
- The dongle's EEPROM serial. The server only ever selects the dongle by serial, never by index.
  The compose file defaults to `00000978`.
- The kernel's DVB-T driver must not claim the dongle. Blacklist it **on the host** (a blacklist
  inside a container has no effect on the host kernel), then replug the dongle:

  ```bash
  echo 'blacklist dvb_usb_rtl28xxu' | sudo tee /etc/modprobe.d/blacklist-rtlsdr.conf
  ```

  ```bash
  sudo modprobe -r dvb_usb_rtl28xxu
  ```

- If the NOAA weather radio container shares the host, apply
  [its patch](contrib/ha-noaa_weather_radio/README.md) so it selects its dongle by serial too.

### Start it

```bash
cd server
```

```bash
cp .env.example .env
```

Check `FISB_SDR_SERIAL` in `.env`. To list the dongles the container can see:

```bash
docker compose run --rm fisb probe
```

Build and start:

```bash
docker compose up -d --build
```

```bash
docker compose logs -f
```

Within a minute or two you should see a line like this every minute (this one is the first
minute of a test capture near Indianapolis; yours will name the stations you hear). Radar
(product 63) arrives in bursts every few minutes, so not every line shows it:

```
INFO [fisb_server.app] last 60s: uplinks=62 station[40.04,-86.26 site=12~medium n=62 rssi=-33.7dB] products[8:17 11:22 12:1 13:12 14:12 413:145] text[METAR:95 WINDS:24 TAF:13 SPECI:10 TAF.AMD:3]
```

`uplinks=0` for several minutes means nothing is being heard. Check the antenna, the serial and
the logs from `[dump978-fa]`. If the dongle isn't found, the log says so and names the serial it
looked for. The receiver is restarted automatically if uplinks stop.

### Send back the recordings

After a few hours (a day is better), look at what was heard:

```bash
docker compose run --rm fisb survey /data/recordings/uplink-*.txt.gz
```

Then pack the recordings and attach the archive to your next message:

```bash
tar czf fisb-m0.tgz -C data/recordings .
```

What the recordings contain: FIS-B ground uplinks as dump978 raw lines, and per-minute
statistics. Aircraft downlinks are dropped before they are parsed and never written. The one
part of an uplink that lists aircraft (service-status frames, type 15) is zeroed. Your home
location isn't in them. The positions of the ground stations you hear are, and those suggest
roughly where you are.

## Development

```bash
cd server
```

```bash
pip install -e '.[test]' ruff
```

```bash
pytest
```

```bash
ruff check .. && python ../tools/check_offline.py
```

CI runs lint, the offline check, the server tests on Python 3.12 and 3.13, and an image build
whose checks all run with networking disabled.

## Licence

MIT, see [LICENSE](LICENSE). Third-party code, data and the dump978-fa binary in the image are
covered in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
