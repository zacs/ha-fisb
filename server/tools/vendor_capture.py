"""Turn a dump978 raw capture into a test fixture.

Keeps only ``+`` ground-uplink lines. Aircraft downlinks (``-``), metadata and anything else are
dropped, and service-status frames (type 15, which list aircraft addresses) are zeroed, exactly
as the recorder does. The output is gzip with a fixed timestamp, so it is reproducible.

    python tools/vendor_capture.py INPUT [INPUT...] -o tests/fixtures/NAME.txt.gz
"""

from __future__ import annotations

import argparse
import gzip
import sys

from fisb_server.decode.uplink import scrub_service_status
from fisb_server.ingest import RawUplink, file_lines, parse_line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("inputs", nargs="+")
    parser.add_argument("-o", "--output", required=True)
    args = parser.parse_args(argv)
    kept = dropped = scrubbed = 0
    with open(args.output, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as out:
        for line in file_lines(args.inputs):
            parsed = parse_line(line)
            if not isinstance(parsed, RawUplink):
                dropped += parsed is not None
                continue
            payload, n = scrub_service_status(parsed.payload)
            scrubbed += n
            out.write(parsed.to_line(payload).encode("ascii") + b"\n")
            kept += 1
    print(
        f"{args.output}: {kept} uplinks kept, {dropped} other lines dropped, {scrubbed} service-status frames zeroed",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
