# Test fixtures

Real FIS-B captures in dump978 raw format, reduced with `tools/vendor_capture.py`:

- only `+` ground-uplink lines are kept (aircraft downlinks and metadata are dropped)
- information frames of type 15 (service status, which lists aircraft addresses) are zeroed
- the gzip header carries no timestamp or file name, so the output is reproducible

Nothing else is changed: payload bytes and dump978's `rs`, `rssi` and `t` fields are as captured.

| File | Source | Licence | Contents |
|---|---|---|---|
| `tg30-uplinks.txt.gz` | [rand-projects/fisb-decode](https://github.com/rand-projects/fisb-decode) commit `c3d3b0473429336b1a98672b2e8b276c24d49765`, `tg/tg-source/generated/tg30.978` (the author's own capture; sha256 `6df9e567…d45583`) | BSD-2-Clause-Patent | 963 uplinks over 7.6 min, 2020-10-30 08:52–09:00 UTC, one medium-tier station near Indianapolis. Products 8, 11–14, 63, 64, 70, 71, 84, 90, 91, 103 and 413. Four regional NEXRAD frames 2 min apart, one CONUS frame. |
| `fa-sample-uplinks.txt.gz` | [flightaware/dump978](https://github.com/flightaware/dump978) tag v11.1 (`f40aa9a0d2d0a0067c0c628b44ba316f7049b8ce`), `sample-data.txt.gz` (sha256 `86248797…f9ae24`) | BSD-2-Clause | 704 uplinks from one medium-tier station near San Jose (439 downlink lines dropped). Products 8, 11–13, 63 and 413; one regional NEXRAD frame. |

Full licence texts are in [THIRD_PARTY_NOTICES.md](../../../THIRD_PARTY_NOTICES.md).

To regenerate:

```bash
python tools/vendor_capture.py path/to/tg30.978 -o tests/fixtures/tg30-uplinks.txt.gz
python tools/vendor_capture.py path/to/sample-data.txt.gz -o tests/fixtures/fa-sample-uplinks.txt.gz
```

Your own M0 recordings are already in this form: the recorder applies the same rules.
