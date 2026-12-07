"""Command line: ``fisb run | survey | probe | healthcheck``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

from fisb_server import __version__
from fisb_server.config import ConfigError, load_config


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        stream=sys.stderr,
    )


def cmd_run(args: argparse.Namespace) -> int:
    from fisb_server.app import Service

    try:
        cfg = load_config(args.config)
    except ConfigError as err:
        _setup_logging("INFO")
        logging.getLogger("fisb").error("configuration error: %s", err)
        return 2
    _setup_logging(cfg.logging.level)
    asyncio.run(Service(cfg).run())
    return 0


def cmd_survey(args: argparse.Namespace) -> int:
    from fisb_server.ingest import file_lines
    from fisb_server.survey import Survey

    survey = Survey()
    for line in file_lines(args.files):
        survey.add_line(line)
    if args.json:
        print(json.dumps(survey.to_dict(), indent=2))
    else:
        print(survey.report())
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    from fisb_server.probe import find_dongles

    try:
        dongles, output = find_dongles()
    except FileNotFoundError:
        print("SoapySDRUtil is not installed (it is in the server image).", file=sys.stderr)
        return 2
    if not dongles:
        print("No RTL-SDR dongles found.")
        if args.verbose:
            print(output)
        return 1
    print("RTL-SDR dongles found (select by serial, never by index):")
    for d in dongles:
        print(f"  serial {d.serial!r:14s} {d.label}")
    serials = [d.serial for d in dongles]
    dupes = {s for s in serials if serials.count(s) > 1}
    if dupes:
        print(
            "\nWARNING: several dongles share serial(s) "
            + ", ".join(sorted(dupes))
            + ". Give each a unique serial with rtl_eeprom -d <index> -s <serial> "
            "(with only that dongle plugged in), then replug it."
        )
    return 0


def cmd_healthcheck(args: argparse.Namespace) -> int:
    """Exit 0 if the service loop is alive (status file fresh). Says nothing about signal."""
    try:
        cfg = load_config(args.config)
    except ConfigError as err:
        print(f"configuration error: {err}", file=sys.stderr)
        return 1
    path = Path(cfg.storage.data_dir) / "status.json"
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        print("no status file yet", file=sys.stderr)
        return 1
    limit = 3 * cfg.logging.stats_interval_seconds + 30
    if age > limit:
        print(f"status file is {age:.0f} s old (limit {limit} s)", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fisb", description="Offline FIS-B weather server. Not for flight use.")
    parser.add_argument("--version", action="version", version=f"fisb-server {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="run the receiver service")
    p.add_argument("--config", help="YAML config file (default: $FISB_CONFIG or /config/config.yaml)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("survey", help="summarise recordings: stations, products, radar coverage")
    p.add_argument("files", nargs="+", help="recording files (.txt.gz or plain dump978 raw output)")
    p.add_argument("--json", action="store_true", help="print JSON instead of a report")
    p.set_defaults(func=cmd_survey)

    p = sub.add_parser("probe", help="list connected RTL-SDR dongles and their serials")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("healthcheck", help="container health check")
    p.add_argument("--config")
    p.set_defaults(func=cmd_healthcheck)

    args = parser.parse_args(argv)
    return args.func(args)
