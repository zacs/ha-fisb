"""Stand-in for dump978-fa in tests. Behaviour is chosen by FAKE_DUMP978_MODE:

nodevice  print dump978-fa's missing-dongle error and exit 2
crash     exit 1 at once
idle      listen on --raw-port and send nothing
serve     listen on --raw-port; send a metadata line, then FAKE_DUMP978_FEED's lines, each
          uplink followed by an aircraft downlink line
"""

import asyncio
import gzip
import json
import os
import sys
import time


def main() -> int:
    args = sys.argv[1:]
    if os.environ.get("FAKE_DUMP978_ARGS"):
        with open(os.environ["FAKE_DUMP978_ARGS"], "a") as fh:
            fh.write(json.dumps(args) + "\n")
    mode = os.environ.get("FAKE_DUMP978_MODE", "idle")
    sdr = args[args.index("--sdr") + 1]
    if mode == "nodevice":
        print(f"Configuration error: No matching SoapySDR device found for {sdr}", file=sys.stderr, flush=True)
        return 2
    if mode == "crash":
        print("something went wrong", flush=True)
        return 1
    host, _, port = args[args.index("--raw-port") + 1].rpartition(":")
    lines = []
    if mode == "serve":
        with gzip.open(os.environ["FAKE_DUMP978_FEED"], "rt") as fh:
            lines = fh.readlines()

    async def handle(reader, writer):
        writer.write(b"!program=dump978-fa;version=fake;fecfix=1;\n")
        for line in lines:
            writer.write(line.encode() + b"-00a66ef135445d525a0c0519119021204800;rs=1;rssi=-20.0;\n")
            await writer.drain()
        await asyncio.sleep(3600)

    async def serve():
        server = await asyncio.start_server(handle, host or "127.0.0.1", int(port))
        print(f"listening on {port} at {time.time():.0f}", flush=True)
        async with server:
            await server.serve_forever()

    asyncio.run(serve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
