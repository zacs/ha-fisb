# Patch for ha-noaa_weather_radio: select the RTL-SDR by serial

[`0001-Select-the-RTL-SDR-by-serial.patch`](0001-Select-the-RTL-SDR-by-serial.patch) is for
the `ha-noaa_weather_radio` repository, made against commit `9a25103` ("fix name").

## Why

The NOAA container picks its dongle by index (`RTL_SDR_DEVICE_INDEX`, default `0`). With the
978 MHz FIS-B dongle on the same host, index 0 is whichever dongle USB enumerates first, which
can change after a reboot or replug. The two containers could then swap dongles, and each would
listen on the wrong frequency. fisb-server always selects its dongle by serial. This patch lets
the NOAA container do the same.

## What it changes

- `RTL_SDR_DEVICE`: the dongle's serial (recommended) or index, passed to `rtl_fm -d`.
  `RTL_SDR_DEVICE_INDEX` still works when `RTL_SDR_DEVICE` is unset, so existing setups keep
  working. Selecting by index logs a warning.
- The startup probe uses `rtl_test -d "$RTL_SDR_DEVICE" -t` instead of `rtl_eeprom`.
  `rtl_eeprom` reads `-d` with `atoi`, so it only takes an index. `rtl_test` matches a serial
  the same way `rtl_fm` does, and its exit status says whether the dongle was opened.
- `same_test.py` reads the same setting.
- README: how to list serials, how to give a dongle a unique serial with `rtl_eeprom`, and
  which serials librtlsdr would read as an index (`00000000`, `00000001`: avoid them).

## Apply

```bash
cd ha-noaa_weather_radio
git am /path/to/ha-fisb/contrib/ha-noaa_weather_radio/0001-Select-the-RTL-SDR-by-serial.patch
```

Then give each dongle its own serial if they share one (many ship as `00000001`), and set it in
the NOAA container's `.env`, for example:

```bash
RTL_SDR_DEVICE=00000162
```

The FIS-B dongle keeps `00000978` (`FISB_SDR_SERIAL` in `server/.env`).

## Checked

- The patch applies with `git am` to `9a25103` and gives the same tree as the commit it was made
  from.
- `bash -n` on `entrypoint.sh`. The probe loop was run against a stub `rtl_test`: a busy dongle
  makes it retry, an opened one makes it return, and the `RTL_SDR_DEVICE_INDEX` fallback works.
- librtlsdr's matching rules and `rtl_test`'s exit codes were read from the osmocom rtl-sdr
  v2.0.3 source. The NOAA image installs Debian bookworm's rtl-sdr 0.6.0, which was not checked
  line by line. Nothing was tried on real hardware. After applying, check the log for
  `RTL-SDR Using device N: …`. If the probe fails, the log lists every dongle found, with its
  serial.
