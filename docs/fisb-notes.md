# FIS-B notes: what was checked, against what

This file records the facts about FIS-B that the design depends on, where each one
came from, and how sure we are. Every row carries a status:

- **Verified**: an FAA document says it, or two independent decoders agree **and** a real capture
  shows it.
- **Decoder**: from decoder source code only (usually fisb-decode's reading of DO-358B). Plausible, but
  not checked against the standard text.
- **Open**: unresolved. The design must not depend on it until a fixture settles it.

DO-358B itself (RTCA, paywalled) was **not** consulted. Where a fact is attributed to DO-358B
below, it comes from comments and code in `rand-projects/fisb-decode`, whose author worked from the
standard.

Last checked: 2026-12-07.

## Sources

| Key | Source | What it is |
|---|---|---|
| AIM | FAA Aeronautical Information Manual, Chapter 7 §1, web edition, **Change 3, effective 2026-07-09** (`faa.gov/air_traffic/publications/atpubs/aim_html/chap7_section_1.html`) | Current FAA product cadence and look-ahead tables |
| AC | FAA AC 00-63B, *Use of Cockpit Displays of Digital Weather and Aeronautical Information*, 2024-06-03, Appendix A | Product descriptions, tiers, airport-size filtering |
| GDL90 | Garmin GDL 90 Data Interface Specification 560-1058-00 Rev A (2007), hosted by FAA (`faa.gov/.../GDL90_Public_ICD_RevA.PDF`) §5.1.3 | NEXRAD intensity-to-dBZ table, worked decode example |
| FD | `flightaware/dump978` @ f40aa9a (2026-07-01), `uat_message.cc`, `dump978_main.cc` | dump978-fa raw output format, CLI |
| MD | `mutability/dump978` (archived), `uat_decode.c`, `extract_nexrad.c` | Uplink, APDU and NEXRAD block geometry (DO-267A era) |
| FD358 | `rand-projects/fisb-decode` (DO-358B based), `fisb/level0/*`, `fisb/level2/*` | APDU header (DO-358B), global blocks, DLAC, 413 text, expiry times |
| tg30 | `fisb-decode/tg/tg-source/generated/tg30.978`: a real 963-uplink capture from one ground station near 40.04 N, 86.26 W, about 7 minutes | Real-data cross-check |
| FAS | `flightaware/dump978/sample-data.txt.gz`: 704 uplinks from one station near 37.32 N, 121.76 W | Real-data cross-check |

I decoded the two captures with a throwaway script to check the claims below. Results are quoted
where they are used.

## 1. dump978-fa raw output (input format)

| Fact | Status | Source |
|---|---|---|
| One message per line. First char: `+` uplink, `-` downlink (ADS-B), `!` metadata. | Verified | FD `uat_message.cc` `operator<<` |
| Uplink payload is the post-FEC **432 bytes**, as 864 hex chars, then `;`. | Verified | FD + both captures (864 hex chars) |
| Optional trailing fields `rs=<errors>;` `rssi=<dB>;` `t=<unix s>.<ms>;` `rt=<raw ts>;`. | Verified | FD |
| `--raw-port` sends an initial `!program=dump978-fa;version=…;fecfix=1;` header line; `--raw-legacy-port` doesn't. | Verified | FD `dump978_main.cc` |
| Device selection: `--sdr driver=rtlsdr,serial=00000978`. Gain: `--sdr-gain <dB>` or `--sdr-auto-gain` (default: max gain). | Verified | FD README + `dump978_main.cc` |
| Latest release tag `v11.1`. | Verified | `git ls-remote` |

The ingest drops every line that doesn't start with `+` or `!`, before parsing, so aircraft
downlinks never reach the decoder.

## 2. Ground uplink structure

| Fact | Status | Source |
|---|---|---|
| 432 bytes = 8-byte UAT-specific header + 424 bytes application data. | Verified | MD, FD358, captures |
| Header: 23-bit latitude and 24-bit longitude of the **ground station** (×360/2²⁴), position-valid bit, UTC-coupled bit, app-data-valid bit, 5-bit slot ID, 4-bit TIS-B site ID. | Verified | MD `uat_decode_uplink_mdb`, FD358 |
| The position-valid bit is **clear** on real uplinks although the position is right: all 963 tg30 uplinks and all 704 FAS uplinks have it clear, UTC-coupled set and app-data-valid set. MD's decoder notes the same and uses the position anyway. Nothing in ha-fisb may depend on this bit. | Verified | tg30, FAS, MD comment in `uat_decode_uplink_mdb` |
| Application data = sequence of information frames: 9-bit length, 4-bit frame type, then payload. Length 0 + type 0 ends the list. | Verified | MD, FD358 |
| On air an uplink is a 36-bit sync word plus 6 Reed-Solomon blocks of 736 bits (576 data + 160 parity): 4452 bits at 1.041667 Mbit/s, so **4.27 ms**. | Verified | FD `uat_protocol.h` (`SYNC_BITS`, `UPLINK_BLOCK_BITS`, `UPLINK_BLOCKS_PER_FRAME`), MD `uat.h` |
| Uplinks are sent only near the **start of each second**, in 32 slots about 5.5 ms apart; the slot ID in the header says which. A station changes slot from second to second. `fisb rfcheck` relies on this timing to tell uplinks from interference. | Verified | tg30: receive time against slot ID fits 5.58 ms per slot (residual SD 14 ms, which is dump978's timestamp jitter); every receive time falls 42–253 ms after the second; the one station used all 32 slots, 1–3 uplinks per second |
| Frame type 0 = FIS-B APDU, 14 = Current Report List (CRL), 15 = service status. | Verified | FD358; seen in tg30 (0: 6169, 14: 17, 15: 46) |
| **Type 15 service-status frames list 24-bit addresses of aircraft** receiving TIS-B/ADS-R service. | Decoder | FD358 `service_status_frame.py` (cites DO-282C) |
| TIS-B site ID maps to station class / packets per second: ≥13 → 4/s, 10–12 → 3/s, 5–9 → 2/s, 1–4 → 1/s. fisb-decode uses this for Reception Success Rate. | Decoder | FD358 `expectedPacketsPerSecond` |
| Mapping that class to the altitude tier (high / medium / low / surface) | **Open**, but consistent: tg30's station has site ID 12, and its regional radar spans ±200 NM, the medium-tier look-ahead (§5). | tg30 |

**Consequence:** type-15 frames are aircraft data. The ingest skips them without decoding them,
and the M0 recorder overwrites their payload bytes with zeros before it writes a file. The frame
header stays, so the frame boundaries remain parseable.

## 3. APDU header (DO-358B)

| Fact | Status | Source |
|---|---|---|
| Bits: 3 reserved flags (DO-267A A/G/P), 11-bit **product ID**, S (segmentation) flag, 2-bit time option. | Verified | MD and FD358 agree on bit positions |
| Time option 0: hours (5 bits) + minutes (6 bits); payload at byte 4. Time option 2: month (4) + day (5) + hours + minutes; payload at byte 5. | Verified | FD358; MD's bit layout for t_opt=2 matches; tg30 has only t_opt 0 and 2 |
| t_opt 1 and 3 mean different things in DO-267A (seconds) and DO-358B; DO-358B says they aren't sent. | Decoder | FD358 comment. We log and skip them. |
| S=1 adds a 28-bit segmentation block (product file ID, file length, APDU number). Only TWGO products (8, 11–17) use it. | Decoder | FD358 |
| The APDU time has **no date** for NEXRAD/blocks (t_opt 0). The date must come from the receive time. | Verified | captures |

## 4. Product IDs we care about

Observed in tg30: 8, 11, 12, 13, 14, 63, 64, 70, 71, 84, 90, 91, 103, 413.

| ID | Product | Format | Use in this project |
|---|---|---|---|
| 63 | Regional NEXRAD (MRMS composite reflectivity), global block | Run-length / empty-block | **Nowcast input** |
| 64 | CONUS NEXRAD, global block | same | Context and wider radar picture, when sent |
| 413 | Generic text (DLAC): METAR, SPECI, TAF, TAF.AMD, TAF COR, WINDS, PIREP | Text | **METAR, TAF, winds/temps aloft** |
| 103 | Lightning, global block | Run-length (strike count + polarity) | Nearest-lightning sensor, convective hint |
| 84 | Cloud tops, global block | RLE | Not used unless it adds something |
| 70 / 71 | Icing low / high (per-altitude levels in header bits) | RLE | Not used for now |
| 90 / 91 | Turbulence low / high | RLE | Not used |
| 14 | G-AIRMET (TWGO) | Segmented graphics | Possible later: freezing-level contours |
| 8, 11, 12, 13, 15, 16, 17 | NOTAM/TFR, AIRMET, SIGMET, SUA, CWA, TRA, TMOA (TWGO) | Text/graphics | **Not decoded** (aviation-only) |

Sources: FD358 `apdu_frame.py` dispatch (413; 8,11–17; 63,64,70,71,84,90,91,103) and the tg30 survey.
MD's product-name table predates DO-358B and doesn't list 70/71/84/90/91/103.

### 413 text records
Records start with `METAR`, `SPECI`, `TAF`, `TAF.AMD`, `TAF COR`, `WINDS` or `PIREP`. Seen in tg30
and FAS: METAR 873/147, WINDS 216/35, TAF 90/29, SPECI 40/3, TAF.A 31/4, PIREP 4/6. Records end
with `\x1e` (record separator), and an `\x03` (ETX) can follow.

- `WINDS <3-letter site> <ddhhmm>Z` followed by an FD-style header line and one data line, e.g.
  `WINDS BAM 250000Z  FT  …3000 …` then `P3515+03 3529+00 …`. The forecast hour (6/12/24) isn't
  in the text. It's inferred from the APDU time (product-available time) and the valid time,
  using DO-358B table A-9 as encoded in FD358 `WIND_MATRIX`. (**Decoder**)
- Some military TAFs have no issue time (`TAF KNID 2323/2423 …`) and carry `QNH`, `WND`, `TX/TN`
  remarks. Seen in FAS.

### DLAC text encoding
6-bit characters packed 4 per 3 bytes. Alphabet: `ETX A–Z <26> TAB RS LF | space ! " # $ % & ' ( ) * + , - . / 0–9 : ; < = > ?`.
Index 28 (TAB) means **the next 6-bit character is a count of spaces**.
Status: **Verified** (MD and FD358 alphabets agree). The TAB run-length rule comes from FD358;
real data makes sense with the full 6-bit count, e.g. the WINDS column alignment in FAS.
FD358 has a 4-bit-count hack that it says is for test groups only and is off by default.

## 5. Cadence and look-ahead (what to expect on air)

### Update and transmission intervals
The AIM table, current edition (Change 3, effective 2026-07-09):

| Product | Update interval (source) | Transmission interval (95%) |
|---|---|---|
| MRMS NEXRAD (Regional) | 2 minutes | 2.5 minutes |
| MRMS NEXRAD (CONUS) | 2 minutes | 15 minutes |
| METAR/SPECI | 1 minute (where available), as available otherwise | 5 minutes |
| TAF/AMEND | 6 hours (±15 min) | 10 minutes |
| Winds aloft / Temperature aloft | 12 hours (±15 min) | 10 minutes |
| Lightning strikes | 5 minutes | 5 minutes |
| Cloud tops | 30 minutes | 15 minutes |
| Icing (FIP) | 60 minutes | 15 minutes |
| Turbulence | 1 minute | 15 minutes |
| Graphical-AIRMET | As available | 5 minutes |
| PIREP | As available | 10 minutes |

AIM footnote: "The Update Interval is the rate at which the product data is available from the
source." AIM footnote 3: the intervals for the expanded meteorological products "may be adjusted".

**The two FAA documents disagree.** AC 00-63B (2024) Figure A-4 still says Regional NEXRAD updates
every 5 min (transmitted every 2.5 min), CONUS every 15/15, TAF every 8 hours, and icing, cloud tops
and turbulence every 15 min. The AIM is newer and names the source as MRMS. **Real data sides with
the AIM:** tg30 has regional composites stamped 08:52, 08:54, 08:56 and 08:58, a 2-minute cadence,
about 225 blocks each.

**Design response:** don't hardcode cadences. The server measures each product's actual update
interval and latency (receive time minus product time) and reports them in `/status`. Staleness
limits are config values with defaults derived from the AIM, not constants baked into the code.

### Look-ahead by ground-station tier (AIM and AC 00-63B agree)

| Product | Surface | Low tier | Medium tier | High tier |
|---|---|---|---|---|
| Regional NEXRAD | 150 NM | 150 NM | 200 NM | 250 NM |
| CONUS NEXRAD | **N/A** | **not provided** | CONUS imagery | CONUS imagery |
| METAR | 100 NM | 250 NM | 375 NM | Class B & C airports CONUS-wide + 500 NM |
| TAF | 100 NM | 250 NM | 375 NM | Class B & C airports CONUS-wide + 500 NM |
| Winds & temps aloft | 500 NM | 500 NM | 750 NM | 1,000 NM |

Look-ahead is measured from the **ground station**, not from the receiver. Tier altitude bands
(AC Fig. A-2): high surface–FL240, medium surface–14,000 ft AGL, low surface–3,000 ft AGL, surface
= airport surface radios.

Cross-check: tg30 (site ID 12) regional blocks span 36.67–43.33 N and 90.40–81.60 W around the
station at 40.04 N, 86.26 W. That's ±3.33° of latitude and ±4.4° of longitude, about ±200 NM, which
matches the **medium** tier.

**What this means for a house near Seattle:** a receiver on the ground will hear whatever
stations have line of sight. If the only stations heard are surface or low tier, **no CONUS radar
will arrive** and regional radar reaches only 150 NM from that station. That's still enough for a
2-hour nowcast if the station is near home. Which stations are heard is **Open** until M0
recordings arrive.

### Retention and expiry (DO-358B, via fisb-decode)
NEXRAD regional/CONUS and lightning: 75 min. Turbulence, icing, cloud tops: 105 min. Status:
**Decoder** (FD358 `level2Config.py`, "Standard says …"). fisb-decode's image builder also refuses
to combine radar blocks more than 10 minutes older than the newest. We follow that.

Separately, the AIM warns that data-linked NEXRAD mosaic imagery "may be 15 to 20 minutes older
than indicated on the display". The nowcast therefore advects from the **frame time** to now, and
measures latency instead of assuming it.

## 6. Global block geometry (NEXRAD, lightning, cloud tops)

| Fact | Status | Source |
|---|---|---|
| Block header bytes 0–2: bit 7 = element ID (1 run-length, 0 empty-block bitmap); bit 6 = south hemisphere; bits 5–4 = scale factor (0 high, 1 medium, 2 low, 3 reserved) for products 63/64/84/103; 20-bit block number. | Verified | MD `decode_nexrad`, FD358 `apdu_global_block` agree |
| For 70/71/90/91 bits 6–4 are an altitude level instead (low: 2000 + n·2000 ft; high: 18000 + n·2000 ft). | Decoder | FD358 |
| High-res blocks are 48′ longitude × 4′ latitude, 450 per ring, numbered eastward from 0° E and northward from the equator. Block 0's SW corner is (0 N, 0 E). | Verified | MD, FD358; tg30 extents match the look-ahead table |
| North of 60° only even block numbers are used (96′ wide). | Verified (MD, FD358); irrelevant at 47° N |
| Each block = 128 bins = 32 (lon) × 4 (lat), ordered west→east, then north→south. | Verified | MD, FD358 |
| Scale 1 (medium): same numbering locates the NW corner, bins 5× larger in both axes. Scale 2: 9×. | Verified | MD; tg30 CONUS (product 64) is all scale 1 and spans 20–53 N, 132–60 W |
| Product 63 arrives at scale 0, product 64 at scale 1. | Verified | tg30: 63 → sf 0 (898), 64 → sf 1 (1087); FAS: 63 → sf 0 |
| NEXRAD RLE byte = (run length − 1) in the top 5 bits, intensity in the low 3; runs must total exactly 128. | Verified | MD, FD358 |
| Empty-block bitmap: byte 3 low nibble = bitmap length L; high nibble bits flag blocks b+1…b+4 (LSB first); following bytes flag b+5… The header block b itself is empty. | Verified for scale 0 (MD and FD358 agree) |
| Empty-block stepping at **scale 1**: MD steps 1 block number per bit; FD358 steps 5. | **Open, strong evidence for 5.** All 1087 scale-1 (CONUS) block numbers in tg30 lie on a 5 × 5 lattice: row mod 5 = 4 and column mod 5 = 0 (`server/tests/test_global_block.py`). A step of 1 would name blocks off that lattice. Confirm in M1 by decoding tg30's 55 scale-1 empty-block messages and checking that they tile with the RLE blocks without overlap. Regional (scale 0) is unaffected. |

Size at home latitude (47.6 N):
- Regional bin: 1.5′ × 1′ ≈ **1.87 km (E–W) × 1.85 km (N–S)**. One block ≈ 60 km × 7.4 km.
- CONUS bin: 7.5′ × 5′ ≈ 9.4 km × 9.3 km.

## 7. NEXRAD intensity levels

GDL90 Table 20 "Intensity Encoding of NEXRAD Composite Reflectivity Product" (**Verified**, FAA-hosted
spec). FD358 has the same table for regional NEXRAD:

| Level | dBZ | Weather condition (GDL90) | Marshall–Palmer rate (Z=200R^1.6), mm/h |
|---|---|---|---|
| 0 | < 5 | background | < 0.08 |
| 1 | 5 – 20 | background | 0.08 – 0.65 |
| 2 | 20 – 30 | VIP 1 | 0.65 – 2.7 |
| 3 | 30 – 40 | VIP 2 | 2.7 – 11.5 |
| 4 | 40 – 45 | VIP 3 | 11.5 – 23.7 |
| 5 | 45 – 50 | VIP 4 | 23.7 – 48.6 |
| 6 | 50 – 55 | VIP 5 | 48.6 – 99.9 |
| 7 | ≥ 55 | VIP 6 | > 100 (hail likely) |

GDL90 note 2: "The Intensity Encoded Values 0 (zero) and 1 (one) are considered Background." The
rain rates are our own conversion, labelled as estimates. FIS-B radar carries **no precipitation
type**, so snow is shown as rain.

- **Open:** FD358 says that for **CONUS** NEXRAD, level 0 means "no data" and level 1 means "< 20 dBZ".
  No public primary source confirms this. The nowcast uses regional radar only, so this doesn't
  affect it.
- **Open:** whether the MRMS switch changed level boundaries. Nothing found says so. Check it against
  your recordings: the level histogram, and agreement with METAR precipitation reports.
- **Implication for Seattle:** much drizzle sits below 20 dBZ, so it shows up as level 1 at best,
  and the FAA treats level 1 as background. By your choice, the default "rain" threshold is
  **level 1**, configurable with `FISB_NOWCAST_RAIN_LEVEL`. Level 1 also picks up clutter and virga,
  so a level-1-only signal gets lower confidence.

## 8. Lightning (product 103)

| Fact | Status | Source |
|---|---|---|
| Strike count per bin per transmission, plus polarity; 5-minute update and transmission. | Verified | AC Fig. A-1/A-4, AIM |
| "Age of lightning strikes can be determined from accumulating successive transmissions." | Verified | AC |
| Bin encoding: top bit polarity, low 3 bits count class: 0, 1, 2, 3–5, 6–10, 11–15, >15, 7 = no data. Undocumented `0xF8` = 32 empty bins seen in the wild. | Decoder | FD358 `lightningRL` |
| Scale seen: 0 (high-res), empty-block messages only in tg30. | **Open** (no strikes in the fixture) |
| Not available in Alaska, Hawaii, Guam or Puerto Rico. | Verified | AC |

## 9. Fixtures we can use (licence-checked)

| Fixture | Licence | Notes |
|---|---|---|
| tg30.978 (rand-projects/fisb-decode) | BSD-2-Clause-Patent | **Vendored** as `server/tests/fixtures/tg30-uplinks.txt.gz`, type-15 frames zeroed. Notice in `THIRD_PARTY_NOTICES.md`. |
| FlightAware `sample-data.txt.gz` | BSD-2-Clause | **Vendored** as `server/tests/fixtures/fa-sample-uplinks.txt.gz`, uplinks only, type-15 frames zeroed. Notice in `THIRD_PARTY_NOTICES.md`. |
| GDL90 ICD §5.1.4 worked NEXRAD example (two 424-byte application data fields, a test pattern over northern Oregon) | Garmin document hosted by FAA; quoting test vectors for interoperability testing. To confirm before vendoring. | Known-answer test for block geometry and RLE |
| Your M0 recordings | yours | The main source of truth |

`mutability/dump978` sample data is GPL-2.0+ and **not** vendored.
