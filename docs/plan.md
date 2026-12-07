# ha-fisb: plan

An offline weather forecast for Home Assistant, built only from what an RTL-SDR hears on 978 MHz
(FIS-B ground uplinks). This document covers the architecture, the decoder choice and licences,
the methods, and the milestones. The FIS-B facts it relies on, and their sources, are in
[`fisb-notes.md`](fisb-notes.md).

Status: **agreed 2026-12-07** (decisions in §10). M0 built: waiting for your recordings.

## 0. Ground rules

- **Offline at runtime.** No outbound connections from the server or the integration, except the
  integration talking to your server. No API fallbacks, map tiles, elevation lookups or update
  checks. Data that is needed at runtime (airport coordinates and elevations, coastline) ships in
  the repo or is fetched once at image build time.
- **No aircraft.** Lines from dump978 that start with `-` are dropped before parsing. Info-frame
  type 15 (service status, which lists aircraft addresses) is skipped at ingest and zeroed in
  recordings. No NOTAM/TFR/SUA decoding.
- **Never invent data.** Forecasts stop where the data stops. Stale or expired values make
  entities `unavailable`; old values are not shown as current.
- **Not for flight use.** Stated in the README and in the API `/health` payload.
- **No personal data in the repo.** Home coordinates and the station list live in your config file.
  The example config has placeholder coordinates, and the server refuses to forecast until they are
  set. Diagnostics redact them.

## 1. Architecture

```
                    one Docker container (server/)
 ┌───────────────────────────────────────────────────────────────────────┐
 │                                                                       │
 │  dump978-fa (child process, BSD-2)                                    │
 │    --sdr driver=rtlsdr,serial=00000978 --raw-port 30978               │
 │           │ raw lines on :30978                                       │
 │           ▼                                                           │
 │  ingest ── drop '-' lines ─► uplink decoder ─► APDU / DLAC / blocks   │
 │    │  (also: file replay,       │                    │                │
 │    │   external dump978)        │ ground station     │ products       │
 │    ▼                            ▼ stats, RSSI, RSR   ▼                │
 │  recorder (M0)             SQLite (volume): stations, text products,  │
 │                            radar/lightning frames, metrics            │
 │                                       │                               │
 │                                       ▼                               │
 │                 forecast engine: radar frame assembly → nowcast,     │
 │                 TAF/METAR/winds → hourly + current, lightning,        │
 │                 freezing level                                        │
 │                                       │                               │
 │                                       ▼                               │
 │        aiohttp API  /api/v1/... REST + WebSocket + radar PNG          │
 └───────────────────────────────────────┬───────────────────────────────┘
                                         │ LAN only
                                         ▼
                  Home Assistant: custom_components/fisb_weather
                  (WebSocket push → DataUpdateCoordinator, REST fallback)
```

### Single container
One image, built in stages:
1. **Builder** (Debian trixie): clone `flightaware/dump978` at a pinned tag (`v11.1`) and build
   `dump978-fa` against Boost and SoapySDR.
2. **Runtime** (`debian:trixie-slim`): `libsoapysdr0.8`, `soapysdr0.8-module-rtlsdr`, `librtlsdr`,
   the Boost runtime libraries, Python 3.13, and a venv with our package.

The Python service is PID 1 (via `tini`). It supervises `dump978-fa` as a child process: it
restarts with exponential backoff, probes the dongle by serial before starting, and kills and
restarts the child if no uplinks arrive for a configurable time. Our ingest reads
`127.0.0.1:30978`. That's the same code path as `source: tcp://other-host:30978`, which lets you
point the server at an existing dump978 instead, for example `docker-dump978`.

Why not base the image on `ghcr.io/sdr-enthusiasts/docker-dump978`: that repo has no licence file,
and it brings s6, lighttpd and an aircraft map we don't want. Building dump978-fa from source is
about 20 lines of Dockerfile and gives a reproducible pin.

USB access: `devices: [/dev/bus/usb]` rather than `privileged: true`.

### Dongle conflict with ha-noaa_weather_radio
Your NOAA container selects its dongle **by index** (`rtl_fm -d 0`, probing with `rtl_eeprom -d 0`)
and runs privileged. With two dongles, index 0 is whichever enumerates first. That can be the
978 dongle, and then rtl_fm either fails to claim it or grabs it before we do. Selecting our dongle
by serial protects us, but not the NOAA container. The fix belongs in that repo: select by serial
there too.

Checked in librtlsdr (osmocom `convenience.c`, `rtl_fm.c`, `rtl_test.c`, `rtl_eeprom.c`):
- `rtl_fm -d` and `rtl_test -d` go through `verbose_device_search`. That accepts an index or a
  serial, matched exactly first, then as a prefix, then as a suffix.
- `rtl_eeprom -d` takes an index only (`atoi`), so it can't be the probe for a serial.
- `verbose_device_search` tries the string as a number first (`strtol` base 0, so a leading `0`
  means octal). A serial that parses to a valid index is treated as that index. `00000978` is safe
  (the `9` stops the octal parse). Avoid serials like `00000001`.

The patch is in [`contrib/ha-noaa_weather_radio/`](../contrib/ha-noaa_weather_radio/), ready for
`git am` in that repo.

## 2. Decoder choice and licences

| Project | Licence | Role here |
|---|---|---|
| `flightaware/dump978` (dump978-fa) | BSD-2-Clause; bundles Phil Karn's fec (LGPL) and nlohmann/json (MIT) | **Used as-is**: demodulator and FEC, run as an unmodified separate binary. Not linked into our code. |
| `rand-projects/fisb-decode` | BSD-2-Clause-Patent | **Reference, with small ports**: DO-358B APDU header, DLAC TAB rule, block decoding, winds forecast-hour matrix. Ported functions keep the copyright notice in `THIRD_PARTY_NOTICES.md` and in file headers. |
| `rand-projects/fisb-978` | BSD-2-Clause-Patent | Not needed. It's a demodulator; dump978-fa covers that. |
| `mutability/dump978` | GPL-2.0-or-later | **Read only, never copied.** Used to cross-check bit layouts and block geometry. Facts aren't copyrightable; code is. |
| `Oojimentis/uat978_wx_test` | GPL-3.0 | Not used. |
| `sdr-enthusiasts/docker-dump978` | no licence file found | Not used. Supported only as an optional external source on port 30978. |

**Choice: write a small Python decoder from the spec, porting individual routines from
fisb-decode where they encode DO-358B knowledge.**

- Wrapping the C decoder (mutability `uat_decode.c`) would make the repo GPL. It's also DO-267A
  era: no products 70/71/84/90/91/103, and an older APDU time-option meaning.
- Using fisb-decode wholesale brings MongoDB, a four-level file pipeline and a lot of NOTAM/TWGO
  code we must not run. We need maybe 600 lines of it: uplink header, info frames, APDU header,
  DLAC, global blocks, and 413 text classification.
- A focused decoder is easy to test with known-answer fixtures and keeps the repo permissively
  licensed.

**Repo licence: MIT**, matching ha-noaa_weather_radio. MIT is compatible with BSD-2-Clause and
BSD-2-Clause-Patent sources as long as their notices are kept. *Agreed.*

## 3. Server components

Language: Python 3.13 (Debian trixie's system Python; the code also runs on 3.14).
Runtime dependencies: `aiohttp` (HTTP, WebSocket, TCP client), `numpy`, `scipy` (ndimage,
FFT), `Pillow` (PNG), `PyYAML`. SQLite through the stdlib `sqlite3`, using a single writer thread
in WAL mode. No ORM.

```
server/
  Dockerfile, docker-compose.yml, config.example.yaml, pyproject.toml
  fisb_server/
    __main__.py, cli.py  entry point, subcommands: run | survey | probe | healthcheck (M0); replay (M1)
    app.py               the service: supervision, ingest, recording, per-minute statistics
    survey.py            reception statistics for the log and for `fisb survey`
    config.py            YAML + FISB_* env overrides, validation
    supervisor.py        dump978-fa child process, dongle probe, backoff, watchdog
    ingest.py            TCP 30978 / file replay → uplink stream; drops '-' lines
    recorder.py          M0: hourly-rotated gzip of '+'/'!' lines, type-15 frames zeroed
    decode/              uplink.py apdu.py dlac.py global_block.py geometry.py text413.py
    wx/                  metar.py taf.py winds_aloft.py stations.py sun.py units.py
    store/               db.py schema.sql retention.py
    engine/              radar_frames.py motion.py nowcast.py lightning.py
                         hourly.py temperature.py current.py freezing_level.py
    api/                 app.py ws.py render.py schemas.py
    data/                airports.csv (bundled), winds_sites.csv, coastline.bin
  tests/                 pytest + fixtures/
```

### Bundled offline reference data
- **Airport and station table**: ICAO ID, latitude, longitude, elevation. Built at dev time
  from OurAirports (public domain) and checked into `server/fisb_server/data/`, so runtime never
  looks anything up. FIS-B METARs and TAFs don't carry coordinates, so this is required.
- **Winds-aloft sites**: the 3-letter FD site IDs (`SEA`, …) mapped to coordinates, from the same
  airport and navaid table, with a config override.
- **Coastline and lakes** for the radar PNG: Natural Earth (public domain), simplified and clipped
  to North America. Built once by a script and checked in, a few hundred KB.

### Config (single YAML file, every key also settable as `FISB_<KEY>` env)
```yaml
receiver:
  mode: internal            # internal (spawn dump978-fa) | external
  sdr_serial: "00000978"    # internal mode: always select by serial
  gain: auto                # auto | dB value
  ppm: 0
  external: tcp://127.0.0.1:30978
home:
  latitude: null            # required; no default
  longitude: null
  elevation_m: null         # optional; else from nearest airport
nowcast:
  radius_km: 250
  rain_level: 1             # 1 = ≥5 dBZ (catches drizzle, and more clutter/virga); 2 = ≥20 dBZ
                            # env / docker-compose: FISB_NOWCAST_RAIN_LEVEL
stations:
  auto_radius_km: 100       # pick TAF/METAR stations automatically …
  include: [KSEA, KBFI, KRNT, KPAE, KPWT, KTIW, KOLM]   # … or list them
  weights: {KSMP: 0.2}      # optional per-station overrides
retention:
  radar_hours: 3
  text_hours: 48
recording:
  enabled: false
  dir: /data/recordings
api:
  port: 8978
  token: null               # optional shared secret
```

### Storage (SQLite on `/data`)
- `ground_stations`: lat, lon, TIS-B site ID / class, first/last heard, per-minute counts, RSSI,
  RS errors, reception success rate.
- `text_products`: kind (METAR/SPECI/TAF/WINDS/PIREP), station, issue time, valid from/to, raw
  text, parsed JSON, received at, expires at. TAFs keep the latest issuance per station, and
  amendments replace it. METARs keep 48 h of history, used for temperature trends and scoring.
- `radar_frames`: product (63/64), frame time, first/last block received, block count,
  completeness around home, raw blocks as a compressed blob (about 30 KB per frame before
  compression). Grids are derived on demand, so changing the radius doesn't need old data
  re-decoded.
- `lightning_frames`: same shape.
- `metrics`: per-minute uplink and product counts and measured product latency.

The state survives restarts. On boot, the engine rebuilds the nowcast and forecast from the
database before the first new uplink, so a reboot doesn't blank anything. Values that went stale
while the server was down still show as stale.

## 4. Forecast engine

### 4.1 Radar frame assembly
- Group regional blocks (product 63) by frame time. The APDU time is hh:mm with no date; the date
  comes from the receive time, handling midnight rollover.
- A frame is **closed** when its time is superseded, or when no new block for it has arrived for
  20 s.
- **Missing ≠ dry.** Each bin is a level 0–7 or `unknown`. Empty-block messages mark bins as
  explicitly 0. Bins never received are `unknown`. Gaps from lost packets may be filled from the
  previous frame only if it is ≤ 10 minutes older (the same rule as fisb-decode).
- `completeness` = fraction of bins within the nowcast radius that are known. Below 80%, the
  frame isn't used for motion and confidence drops.

### 4.2 Nowcast (0–2 h at home)
Grid: a local equirectangular window around home at native regional resolution (about 1.9 km
bins). The default 250 km radius gives about 270 × 270 cells.

**Motion estimation.**
1. Take the last 3–6 closed frames within 30 minutes (typical spacing 2 minutes).
2. For each consecutive pair, run **tiled FFT phase correlation**: 32×32-bin tiles (about 60 km)
   with 50% overlap, sub-bin peak fit, and only tiles with at least 5% echo coverage. Phase
   correlation is robust to the coarse 8-level quantisation and cheap with numpy/scipy.
3. Combine the pairs in time order, reject outliers (vector median plus a check against the
   neighbours), and smooth into a motion field with a Gaussian-weighted interpolation.
4. **Fallback to the steering wind** when there are fewer than 3 valid tiles, the frames are
   more than 15 minutes apart, or too little echo exists. The steering wind is the mean of the
   9,000 and 12,000 ft winds aloft (about 700 hPa) from the nearest FD site, using the forecast
   valid closest to now. The output names its source: `radar` or `steering_wind`.

**Extrapolation.** Semi-Lagrangian backward advection of the latest frame in 2-minute steps out to
**120 minutes after now**. Lead times are counted from the frame time, so the measured latency of
5–15 minutes is accounted for. "Intensity at home now" is itself a short extrapolation.

**Outputs.**
- Intensity at home: the level at the home bin and the maximum within 2 km, with the dBZ range and
  an estimated rate in mm/h (Marshall–Palmer midpoint, labelled as an estimate).
- Nearest precipitation (level ≥ `rain_level`): distance in km, bearing in degrees, level.
- Motion vector: speed (km/h), direction of travel and "from" direction, source, confidence.
- Minutes until arrival: the first lead time at which the home neighbourhood (radius 2 km) reaches
  `rain_level` in the deterministic run, plus a 10–90% window from the ensemble. `null` when
  nothing arrives within 120 minutes.
- Precipitation probability at home **within the next 15, 30, 60 and 120 minutes** (cumulative:
  rain at any point in the window).

**Probability.** A 64-member ensemble re-runs the advection with perturbed motion. Speed and
direction are drawn from the spread of the tile vectors, with floors of ±15% and ±15°. A member
"hits" if any bin within a radius r(t) = 2 km + 0.1 km × lead minutes reaches the threshold during
the window. The hit fraction is then multiplied by a persistence-skill factor exp(−t/τ), with
τ = 90 min for stratiform echoes and 40 min when lightning or level ≥ 5 cells are present. It is
also blended toward the TAF-derived hourly precipitation probability with weight (1 − exp(−t/τ)).
So at 2 hours the TAF matters more than the extrapolation.

**Confidence (0–1, with a label)** is the product of factors, each in [0, 1]:
- frames used (3+ → 1)
- frame completeness near home
- motion consistency (1 − normalised tile-vector spread)
- mean phase-correlation peak strength
- frame age (1 at ≤ 5 min, falling to 0 at 20 min)
- agreement between the radar motion and the steering wind

These are documented, exposed per factor in `/nowcast`, and a candidate for tuning once scoring
exists (stretch goal).

**Known limits (stated in the README and the API):**
- Pure advection. It cannot forecast cells forming, growing or decaying. That matters in Puget
  Sound: the **Puget Sound Convergence Zone** and orographic showers form in place, and advection
  won't see them coming.
- MRMS *composite* reflectivity is the maximum in the column. At range, and in the melting layer
  (bright band), it overstates rain at the surface. Virga shows as echo.
- No precipitation type in FIS-B. Rain, snow and mix are inferred from METAR present weather and
  temperatures only.
- Drizzle is mostly below 20 dBZ, so it's level 1 at best, which the FAA treats as background.
  Expect to miss light drizzle.
- Coarse: 8 levels, about 1.9 km bins, frames 2+ minutes apart, latency up to about 20 minutes
  according to the AIM.
- Regional radar reaches 150–250 NM **from the ground station**. If the station heard is far from
  home, the upwind area may be cut off. Completeness reports this.

### 4.3 Hourly forecast (0–~30 h) from TAFs
**TAF parser** (our own, no runtime dependency). It handles:
- `TAF`, `TAF AMD`/`TAF.AMD`, `TAF COR`, missing issue time (military), `NIL`, `CNL`
- groups: `FMddhhmm`, `BECMG dd hh/ddhh`, `TEMPO`, `PROB30`/`PROB40` (with or without `TEMPO`)
- wind (incl. `VRB`, gusts, `00000KT`), visibility (`P6SM`, fractions, `M1/4SM`, metres for
  military), weather codes (intensity, descriptor, phenomena, `VC`, `NSW`)
- sky (`FEW/SCT/BKN/OVC/VV/SKC/NSC`, `CB/TCU`), `WS` wind shear, `QNH`, `TX/TN`, `AMD NOT SKED`,
  `LAST NO AMDS`
- DLAC line breaks and indentation

**Per station, per hour** (top of each hour inside the TAF's valid period):
- Prevailing conditions come from the base forecast, then `FM` groups.
- `BECMG` changes count as complete from the end of their window, and as a 50/50 mix inside it.
- `TEMPO` adds its weather with probability 0.4 for the hours it covers. That's a conservative
  reading of "less than half the period"; configurable.
- `PROB30` and `PROB40` add their weather with probability 0.3 and 0.4.
- Hourly precipitation probability per station is the larger of: prevailing precipitation → 0.85
  (0.5 if only `VCSH`), and the `TEMPO`/`PROB` contributions. These mappings are explicit
  constants, documented, and recalibrated once scoring exists.

**Blending stations.** Each station's weight is

  w = exp(−(d / 40 km)²) × exp(−|Δh| / 300 m) × user_weight

where d is the distance from home and Δh is the station elevation minus home elevation, both from
the bundled table. Stations more than 100 km away, or with an expired TAF, are dropped.
- The distance term: TAF skill is local, and 40 km covers KSEA, KBFI, KRNT, KPAE, KPWT and KTIW
  from central Seattle.
- The elevation term down-weights mountain and pass stations (e.g. KSMP), whose weather differs
  from the lowlands.
- `user_weight` lets you encode things the table can't know, such as an across-the-Sound station
  in a different regime.

Blended outputs:
- Precipitation probability: weighted mean.
- Cloud cover: weighted mean of okta midpoints (FEW 19%, SCT 44%, BKN 75%, OVC/VV 100%).
- Wind: weighted vector mean, plus the weighted maximum gust.
- Condition: if precipitation probability ≥ 50%, the dominant precipitation type (`rainy`,
  `pouring` for `+RA`/`+SHRA`, `lightning-rainy` for TS, `snowy`, `snowy-rainy` for mix or
  freezing precipitation, `hail`); otherwise sky (`sunny`/`clear-night` by local solar elevation,
  `partlycloudy` for SCT, `cloudy` for BKN/OVC), `fog` for FG/BR with visibility < 1 km, and
  `windy`/`windy-variant` for sustained ≥ 25 kt.
- For hours 0–2, precipitation probability is blended with the nowcast, which dominates early.

**Where it stops.** An hour is emitted only if the stations covering it carry ≥ 50% of the total
blend weight. The forecast therefore ends where the nearby TAFs end, typically 24–30 hours out.
**No daily or twice-daily forecast**: about 30 hours of TAF can't produce honest days, and
temperature is the weakest field.

**Temperature (labelled low-confidence)** is a persistence-plus-diurnal model:
- Start from the blended current METAR temperature.
- Apply a diurnal cycle whose amplitude is learned from the last 2–3 days of stored METARs at those
  stations, damped by forecast cloud cover (OVC → about ⅓ amplitude).
- Add an airmass trend from winds/temps aloft: the change in 6,000 ft temperature between the
  6-, 12- and 24-hour FD forecasts, applied with a mixing factor of 0.5.
- Military `TX/TN` groups, when present, anchor the extremes.

Each forecast hour carries `temperature_confidence: "low"`. Dew point is persistence with a
diurnal humidity cap; humidity is derived from it. No pressure forecast.

### 4.4 Current conditions
Use the nearest METAR/SPECI no older than 75 minutes (configurable), within 30 km and 150 m
elevation of home. If there's none, try the next nearest. If none qualifies, current conditions
are unavailable. Fields:
- condition, temperature, dew point, humidity
- pressure: sea-level pressure from `RMK SLPppp` when present, otherwise altimeter setting
- wind speed, gust, bearing
- visibility, cloud coverage
- the station used and the observation age, so you can see which airport is speaking
- precise `T`-group temperatures from the remarks when present

### 4.5 Lightning, freezing level
- **Lightning:** keep 103 frames for 30 minutes. Report the nearest strike bin (distance, bearing,
  age class) and the strike count within 10, 25 and 50 km in the last 15 minutes. Lightning near
  home raises the nowcast's convective flag (shorter τ).
- **Freezing level:** from the nearest winds/temps aloft site, interpolate the 0 °C height between
  FD levels (6,000 ft and up carry temperatures). Below 6,000 ft, extrapolate from the surface METAR
  temperature with a 6.5 °C/km lapse rate. Snow level is roughly freezing level − 300 m; that goes
  in the attributes only, as a hint. G-AIRMET freezing-level contours (product 14) are a possible
  later refinement, if TWGO decoding is worth it.
- **Not used:** cloud tops, icing, turbulence. Nothing in this design gets a measurable improvement
  from them at the surface. We'll revisit if scoring says otherwise.

## 5. API (v1)

Base path `/api/v1`, JSON, every timestamp in UTC ISO 8601, units in SI with explicit unit
fields. Every value block carries `valid_at`, `expires_at` and `source`.

| Endpoint | Content |
|---|---|
| `GET /health` | liveness, version, "not for flight use" |
| `GET /status` | receiver state (child process, dongle, gain); last uplink; ground stations heard (position, class, RSSI, success rate, last heard); uplinks per minute; per-product freshness, measured update interval and latency |
| `GET /current` | current conditions (§4.4) |
| `GET /nowcast` | §4.2 outputs, confidence factors, frame list |
| `GET /forecast/hourly` | hourly entries (§4.3) with per-hour contributing stations |
| `GET /lightning` | nearest strike, counts |
| `GET /radar.png?radius_km=&size=` | locally rendered radar around home: levels colour-coded, unknown hatched, coastline, range rings, home marker, motion arrow. No tiles. |
| `GET /products/{kind}` | raw decoded text products, for debugging |
| `GET /ws` (WebSocket) | push: `snapshot` on connect, then `status`, `current`, `nowcast`, `forecast`, `radar_frame` events; server ping every 20 s |

An optional bearer token is configurable. The server binds to the LAN interface you choose.

## 6. Home Assistant integration (`custom_components/fisb_weather`)

- `manifest.json`: `iot_class: local_push`, `config_flow: true`, no `requirements` (uses HA's
  bundled aiohttp). `hacs.json` with `homeassistant: "2026.10.0"`.
- **Config flow:** host, port, optional token. It validates by calling `/api/v1/health`, and the
  unique ID is the server's instance ID. **Options flow:** rain-imminent threshold (minutes and
  probability), stale-uplink repair delay, polling fallback interval.
- `entry.runtime_data` holds a typed dataclass: API client, coordinator, WebSocket task.
- **Coordinator:** a `DataUpdateCoordinator` holding the merged snapshot.
  - A background WebSocket task (`entry.async_create_background_task`) calls
    `async_set_updated_data` on each push.
  - While the socket is down, `update_interval` switches to REST polling (default 60 s). Reconnects
    use jittered backoff from 1 s up to 60 s, and stop cleanly on unload.
- **Entities**, all with `has_entity_name` and `translation_key`, under one device per server:
  - `weather`: current conditions plus `FORECAST_HOURLY`, built on `SingleCoordinatorWeatherEntity`.
  - Sensors:
    | Sensor | Device class, unit, state class |
    |---|---|
    | precipitation intensity at home | `precipitation_intensity`, mm/h, measurement; plus an `enum` level sensor (none / very light / light / moderate / heavy / very heavy / extreme) |
    | minutes until precipitation | `duration`, min |
    | nearest precipitation distance | `distance`, km |
    | nearest precipitation bearing | no device class, °, `measurement_angle` |
    | storm motion speed | `speed`, km/h |
    | storm motion direction | no device class, °, `measurement_angle` |
    | precipitation probability, next 30 and next 60 min | % |
    | nearest lightning distance | `distance`, km |
    | freezing level | `distance`, m |
    | last uplink | `timestamp` |
    | ground stations heard | count |
    | newest radar frame age | `duration`, s |
  - Binary sensors: `rain_imminent` (configurable thresholds); `receiver_ok` (uplinks within the
    limit and dongle present).
  - Image: an `ImageEntity` serving `/radar.png`, with `image_last_updated` set from the frame time.
- **Staleness:** each entity's `available` is false when its value's `expires_at` has passed or the
  value is missing. A 30-second timer re-evaluates availability, because time passing doesn't
  trigger a coordinator update.
- **Repairs:** create an issue when no uplink has been heard for N minutes (default 30) and delete
  it on recovery. A second issue covers "server unreachable".
- **Diagnostics:** config entry plus the last snapshot, with coordinates and token redacted.
- `strings.json` and `translations/en.json` for the config flow, options, entities, enum states and
  issues. `icons.json` for entity icons.
- No blocking I/O in the event loop; all I/O goes through HA's aiohttp session.

## 7. Testing and CI

- **Server (pytest, Python 3.13):**
  - Decoder known-answer tests: the GDL90 §5.1.4 NEXRAD example, tg30, the FlightAware sample, and
    your recordings once M0 runs. Type-15 frames are zeroed in every vendored fixture.
  - Golden decodes: product counts, block extents and text records per fixture.
  - **Synthetic radar sequences** with known motion (constant translation, rotation, motion field
    plus noise, frames with missing blocks). Tests assert the recovered vector within tolerance
    and the ETA to the minute for a line approaching home.
  - A TAF corpus covering every change-group type, plus METAR and WINDS cases.
  - End-to-end replay: recording → DB → API snapshot.
- **Integration (pytest-homeassistant-custom-component, Python 3.14):** HA 2026.10 requires
  Python ≥ 3.14.2. Tests cover the config and options flows, the coordinator with push and the
  polling fallback, reconnect, stale → unavailable, repairs, diagnostics redaction, and the image
  entity.
- **Offline check, in two layers:**
  1. Static: `tools/check_offline.py` walks the AST of `server/fisb_server` and
     `custom_components/fisb_weather`. It fails on any import of `requests`, `httpx`, `urllib3`,
     `urllib.request`, `http.client`, `ftplib` or `smtplib`. It fails on `aiohttp.ClientSession`
     outside `custom_components/fisb_weather/api.py`. It fails on any string literal matching
     `https?://` or `wss?://` whose host isn't `localhost`, `127.0.0.1`, `0.0.0.0` or a format
     placeholder.
  2. Runtime: a pytest fixture patches `socket.socket.connect` and `getaddrinfo` to fail on any
     non-loopback address, and the end-to-end replay test runs under it.
- **CI (GitHub Actions):** ruff (lint and format check), the offline check, server tests,
  integration tests, `hassfest`, HACS validation, and a Docker build of the server image (amd64;
  arm64 via QEMU on tags).

## 8. Milestones

Each milestone ends with something you can run, plus tests.

| | Deliverable | You run | Done when |
|---|---|---|---|
| **M0** reception proof | Dockerfile (dump978-fa v11.1 built from source) + compose + `fisb run` (with recording on) + `fisb survey` + `fisb probe` | `docker compose up -d`; recordings appear in `./data/recordings`; the logs show per-minute counts | Dongle selected by serial. Hourly gzip files of `+` lines (no `-` lines, type-15 frames zeroed). The per-minute log shows uplinks, ground stations (position, class, RSSI), and product counts by ID and 413 subtype. You send back a few hours of recordings. |
| **M1** decode + store | Decoders (uplink/APDU/DLAC/blocks/413), METAR/TAF/WINDS parsers, SQLite store, `fisb replay` | `fisb replay recording.gz` | Fixtures decode with golden results; radar frames assembled with completeness; scale-1 empty-block stepping settled; restart keeps state |
| **M2** nowcast | Frame grid, motion, extrapolation, ensemble, lightning | `fisb nowcast --at <time>` on a recording | Synthetic tests pass (vector error < 10%, ETA within ±2 min for constant motion); runs on your recordings, with plots in the debug output |
| **M3** hourly + current | TAF blend, temperature model, current conditions, freezing level | `fisb forecast` on a recording | TAF corpus tests pass; the forecast stops where TAFs stop; every field has a source and an expiry |
| **M4** API + PNG | aiohttp app, WebSocket, radar PNG, bundled coastline | `curl :8978/api/v1/status`, open `radar.png` | Endpoints match the documented schema; offline checks pass |
| **M5** HA integration | `custom_components/fisb_weather`, `hacs.json` | Install via HACS or by copying | All entities present; push updates; stale → unavailable; repairs fire |
| **M6** hardening | Watchdog, dongle unplug/replug, signal-fade handling, DB corruption recovery, resource limits | Unplug the dongle, kill the server, block the antenna | Recovery without manual steps; `receiver_ok` and repairs reflect reality; no unbounded growth |
| Stretch | MQTT ingest of Tempest data for bias correction; forecast scoring against METARs and the station; a debug web page | | |

## 9. Risks and unknowns

| Risk | Plan |
|---|---|
| Ground-level reception near Seattle: stations heard, tier, signal | M0 answers it. If only a surface or low-tier station is heard, there will be no CONUS radar and only 150 NM of regional radar. The design already depends only on regional radar. |
| AIM and AC disagree on cadence | Measure actual cadence; no hardcoded intervals |
| Scale-1 empty-block stepping (decoders disagree) | Resolve with tg30 in M1; affects only CONUS |
| CONUS level 0/1 semantics unconfirmed | The nowcast uses regional radar only |
| MRMS level boundaries | Compare the level histogram with METAR precipitation in your data |
| Drizzle under the radar threshold; level 1 also catches clutter and virga | Default `rain_level` 1 (your choice), overridable in docker-compose; confidence is lowered when the home signal is level 1 only |
| PSCZ and orographic development | Stated as a limit; the TAF blend carries some of it |
| TAF temperature weakness | Labelled low-confidence; scoring (stretch) will quantify it |
| Dongle contention with the NOAA container | Select by serial here; recommend the same there (§1) |
| GDL90 example reuse terms | Confirm before vendoring; otherwise generate an equivalent synthetic test |

## 10. Decisions (2026-12-07)

1. **Licence:** MIT.
2. **Container shape:** one image that builds dump978-fa and runs it as a child process, with an
   option to read an external dump978 instead.
3. **Rain threshold:** default **level 1** (≥ 5 dBZ), so drizzle-range echoes count as rain. It is
   a flag in docker-compose (`FISB_NOWCAST_RAIN_LEVEL`, 1–7). Level-1-only signals get lower
   confidence, because level 1 also carries clutter and virga.
4. **Forecast:** hourly only. No daily or twice-daily.
5. **NOAA dongle selection:** delivered as a patch file for ha-noaa_weather_radio
   (`contrib/ha-noaa_weather_radio/`).
