"""Reception statistics: what was heard, from which ground stations, which products.

Used for the per-minute log of the running service and by ``fisb survey`` on recordings.
Only uplinks are counted in detail. Aircraft downlinks are counted as a number and nothing else.
"""

from __future__ import annotations

import itertools
import math
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from fisb_server.decode.apdu import ApduError, parse_apdu_header
from fisb_server.decode.dlac import decode_dlac, split_records
from fisb_server.decode.global_block import BlockError, block_bounds, parse_block_header
from fisb_server.decode.products import (
    GLOBAL_BLOCK_PRODUCTS,
    LIGHTNING,
    NEXRAD_CONUS,
    NEXRAD_REGIONAL,
    TEXT,
    product_name,
    text_kind,
)
from fisb_server.decode.uplink import (
    FRAME_TYPE_APDU,
    FRAME_TYPE_SERVICE_STATUS,
    UplinkError,
    UplinkHeader,
    iter_info_frames,
    parse_header,
)
from fisb_server.ingest import DOWNLINK, MALFORMED, LineKind, Metadata, RawUplink, parse_line

FRAME_TIME_PRODUCTS = (NEXRAD_REGIONAL, NEXRAD_CONUS, LIGHTNING)
NM_PER_DEGREE = 60.0


@dataclass
class StationStats:
    latitude: float
    longitude: float
    tisb_site_id: int
    tier_guess: str
    expected_rate: int
    uplinks: int = 0
    rssi_sum: float = 0.0
    rssi_count: int = 0
    rs_errors: int = 0
    first_seen: float | None = None
    last_seen: float | None = None

    @property
    def mean_rssi(self) -> float | None:
        return self.rssi_sum / self.rssi_count if self.rssi_count else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "latitude": round(self.latitude, 4),
            "longitude": round(self.longitude, 4),
            "tisb_site_id": self.tisb_site_id,
            "tier_guess": self.tier_guess,
            "expected_uplinks_per_second": self.expected_rate,
            "uplinks": self.uplinks,
            "mean_rssi_db": None if self.mean_rssi is None else round(self.mean_rssi, 1),
            "rs_errors": self.rs_errors,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
        }


@dataclass
class Extent:
    north: float = -90.0
    south: float = 90.0
    west: float = 180.0
    east: float = -180.0
    blocks: int = 0

    def add(self, n: float, s: float, w: float, e: float) -> None:
        self.north = max(self.north, n)
        self.south = min(self.south, s)
        self.west = min(self.west, w)
        self.east = max(self.east, e)
        self.blocks += 1


@dataclass
class Survey:
    uplinks: int = 0
    downlinks_dropped: int = 0
    malformed_lines: int = 0
    metadata: list[dict[str, str]] = field(default_factory=list)
    uplinks_without_app_data: int = 0
    malformed_uplinks: int = 0
    service_status_frames: int = 0
    frame_types: Counter[int] = field(default_factory=Counter)
    products: Counter[int] = field(default_factory=Counter)
    apdu_errors: Counter[str] = field(default_factory=Counter)
    text_kinds: Counter[str] = field(default_factory=Counter)
    block_scales: Counter[tuple[int, int]] = field(default_factory=Counter)
    frame_times: dict[int, Counter[str]] = field(default_factory=dict)
    extents: dict[int, Extent] = field(default_factory=dict)
    stations: dict[str, StationStats] = field(default_factory=dict)
    first_time: float | None = None
    last_time: float | None = None
    last_uplink_time: float | None = None

    def add_line(self, line: str, now: float | None = None) -> RawUplink | Metadata | LineKind | None:
        """Account for one raw line and return what it parsed to (see ``parse_line``)."""
        parsed = parse_line(line)
        if parsed is None:
            return None
        if parsed is DOWNLINK:
            self.downlinks_dropped += 1
        elif parsed is MALFORMED:
            self.malformed_lines += 1
        elif isinstance(parsed, Metadata):
            if len(self.metadata) < 10:
                self.metadata.append(parsed.fields)
        else:
            self.add_uplink(parsed, now)
        return parsed

    def add_uplink(self, up: RawUplink, now: float | None = None) -> None:
        t = up.rx_time if up.rx_time is not None else now
        if t is not None:
            self.first_time = t if self.first_time is None else min(self.first_time, t)
            self.last_time = t if self.last_time is None else max(self.last_time, t)
            self.last_uplink_time = self.last_time
        header = parse_header(up.payload)
        self.uplinks += 1
        self._add_station(header, up, t)
        if not header.app_data_valid:
            self.uplinks_without_app_data += 1
            return
        try:
            for frame in iter_info_frames(up.payload):
                self.frame_types[frame.frame_type] += 1
                if frame.frame_type == FRAME_TYPE_SERVICE_STATUS:
                    self.service_status_frames += 1
                    continue  # aircraft addresses: never decoded
                if frame.frame_type == FRAME_TYPE_APDU:
                    self._add_apdu(frame.data)
        except UplinkError:
            self.malformed_uplinks += 1

    def _add_station(self, header: UplinkHeader, up: RawUplink, t: float | None) -> None:
        key = header.station_key
        st = self.stations.get(key)
        if st is None:
            st = StationStats(
                latitude=header.latitude,
                longitude=header.longitude,
                tisb_site_id=header.tisb_site_id,
                tier_guess=header.tier_guess,
                expected_rate=header.expected_rate,
            )
            self.stations[key] = st
        st.uplinks += 1
        if up.rssi is not None:
            st.rssi_sum += up.rssi
            st.rssi_count += 1
        if up.rs_errors:
            st.rs_errors += up.rs_errors
        if t is not None:
            st.first_seen = t if st.first_seen is None else min(st.first_seen, t)
            st.last_seen = t if st.last_seen is None else max(st.last_seen, t)

    def _add_apdu(self, data: bytes) -> None:
        try:
            apdu = parse_apdu_header(data)
        except ApduError as err:
            self.apdu_errors[str(err)] += 1
            return
        pid = apdu.product_id
        self.products[pid] += 1
        payload = data[apdu.payload_offset :]
        if pid == TEXT:
            for record in split_records(decode_dlac(payload)):
                self.text_kinds[text_kind(record)] += 1
        elif pid in GLOBAL_BLOCK_PRODUCTS:
            try:
                bh = parse_block_header(pid, payload)
            except BlockError as err:
                self.apdu_errors[f"{pid}: {err}"] += 1
                return
            self.block_scales[(pid, bh.scale)] += 1
            if pid in FRAME_TIME_PRODUCTS:
                self.frame_times.setdefault(pid, Counter())[apdu.hhmm] += 1
                b = block_bounds(bh.block_number, bh.scale, bh.southern)
                self.extents.setdefault(pid, Extent()).add(b.north, b.south, b.west, b.east)

    # ----------------------------------------------------------------- reporting

    def cadence_minutes(self, product_id: int) -> float | None:
        """Median spacing between distinct frame times of a block product, in minutes."""
        times = self.frame_times.get(product_id)
        if not times or len(times) < 2:
            return None
        minutes = sorted({int(t[:2]) * 60 + int(t[3:]) for t in times})
        if len(minutes) < 2:
            return None
        # Gaps around the 24-hour clock; the largest is the time outside the observation, which
        # also handles frames either side of midnight UTC.
        gaps = [b - a for a, b in itertools.pairwise(minutes)]
        gaps.append(minutes[0] + 1440 - minutes[-1])
        gaps.remove(max(gaps))
        return statistics.median(gaps)

    def reach_nm(self, product_id: int) -> float | None:
        """Half-width of a block product's extent around the single station heard, in NM."""
        ext = self.extents.get(product_id)
        if ext is None or len(self.stations) != 1:
            return None
        st = next(iter(self.stations.values()))
        dlat = max(ext.north - st.latitude, st.latitude - ext.south) * NM_PER_DEGREE
        coslat = math.cos(math.radians(st.latitude))
        dlon = max(ext.east - st.longitude, st.longitude - ext.west) * NM_PER_DEGREE * coslat
        return round(max(dlat, dlon))

    def to_dict(self) -> dict[str, Any]:
        return {
            "first_time": self.first_time,
            "last_time": self.last_time,
            "uplinks": self.uplinks,
            "downlinks_dropped": self.downlinks_dropped,
            "malformed_lines": self.malformed_lines,
            "malformed_uplinks": self.malformed_uplinks,
            "uplinks_without_app_data": self.uplinks_without_app_data,
            "service_status_frames_skipped": self.service_status_frames,
            "frame_types": {str(k): v for k, v in sorted(self.frame_types.items())},
            "products": {str(k): v for k, v in sorted(self.products.items())},
            "text_kinds": dict(self.text_kinds.most_common()),
            "apdu_errors": dict(self.apdu_errors),
            "block_scales": {f"{p}/sf{s}": n for (p, s), n in sorted(self.block_scales.items())},
            "frame_times": {str(p): dict(sorted(c.items())) for p, c in sorted(self.frame_times.items())},
            "cadence_minutes": {str(p): self.cadence_minutes(p) for p in sorted(self.frame_times)},
            "extents": {
                str(p): {
                    "north": round(e.north, 3),
                    "south": round(e.south, 3),
                    "west": round(e.west, 3),
                    "east": round(e.east, 3),
                    "blocks": e.blocks,
                    "reach_nm": self.reach_nm(p),
                }
                for p, e in sorted(self.extents.items())
            },
            "stations": {k: s.to_dict() for k, s in sorted(self.stations.items())},
        }

    def summary_line(self) -> str:
        """One compact line for the per-minute log."""
        parts = [f"uplinks={self.uplinks}"]
        if self.downlinks_dropped:
            parts.append(f"downlinks_dropped={self.downlinks_dropped}")
        if self.malformed_lines or self.malformed_uplinks:
            parts.append(f"malformed={self.malformed_lines + self.malformed_uplinks}")
        for st in sorted(self.stations.values(), key=lambda s: -s.uplinks):
            rssi = "" if st.mean_rssi is None else f" rssi={st.mean_rssi:.1f}dB"
            parts.append(
                f"station[{st.latitude:.2f},{st.longitude:.2f} site={st.tisb_site_id}"
                f"~{st.tier_guess} n={st.uplinks}{rssi}]"
            )
        if self.products:
            prods = " ".join(f"{pid}:{n}" for pid, n in sorted(self.products.items()))
            parts.append(f"products[{prods}]")
        if self.text_kinds:
            kinds = " ".join(f"{k}:{n}" for k, n in self.text_kinds.most_common())
            parts.append(f"text[{kinds}]")
        return " ".join(parts)

    def report(self) -> str:
        """Multi-line human-readable report for ``fisb survey``."""
        d = self.to_dict()
        lines = []
        span = ""
        if self.first_time is not None and self.last_time is not None:
            span = f" over {(self.last_time - self.first_time) / 60:.1f} min"
        lines.append(f"Uplinks: {self.uplinks}{span}")
        lines.append(
            f"Aircraft downlinks dropped (not decoded): {self.downlinks_dropped}; "
            f"service-status frames skipped: {self.service_status_frames}"
        )
        if self.malformed_lines or self.malformed_uplinks:
            lines.append(f"Malformed lines: {self.malformed_lines}; malformed uplinks: {self.malformed_uplinks}")
        lines.append("")
        lines.append("Ground stations:")
        for st in sorted(self.stations.values(), key=lambda s: -s.uplinks):
            rssi = "n/a" if st.mean_rssi is None else f"{st.mean_rssi:.1f} dB"
            rate = ""
            if st.first_seen is not None and st.last_seen and st.last_seen > st.first_seen:
                per_s = st.uplinks / (st.last_seen - st.first_seen)
                rate = f", {per_s:.2f}/s of {st.expected_rate}/s expected"
            lines.append(
                f"  {st.latitude:9.4f} {st.longitude:10.4f}  TIS-B site {st.tisb_site_id:2d} "
                f"(~{st.tier_guess} tier)  uplinks {st.uplinks}{rate}, mean RSSI {rssi}, "
                f"RS errors {st.rs_errors}"
            )
        lines.append("")
        lines.append("Products:")
        for pid, n in sorted(self.products.items()):
            lines.append(f"  {pid:4d} {product_name(pid):18s} {n}")
        if self.text_kinds:
            lines.append("")
            lines.append("Text records (product 413):")
            for kind, n in self.text_kinds.most_common():
                lines.append(f"  {kind:8s} {n}")
        for pid in FRAME_TIME_PRODUCTS:
            if pid not in self.frame_times:
                continue
            lines.append("")
            ext = d["extents"].get(str(pid), {})
            reach = ext.get("reach_nm")
            reach_txt = f", reach about {reach} NM from the station" if reach is not None else ""
            cadence = self.cadence_minutes(pid)
            cad_txt = f", median cadence {cadence:g} min" if cadence is not None else ""
            lines.append(f"{product_name(pid)} ({pid}): {len(self.frame_times[pid])} frame times{cad_txt}{reach_txt}")
            if ext:
                lines.append(
                    f"  extent {ext['south']:.2f}..{ext['north']:.2f} N, "
                    f"{ext['west']:.2f}..{ext['east']:.2f} E, {ext['blocks']} blocks"
                )
            times = " ".join(f"{t}({n})" for t, n in sorted(self.frame_times[pid].items()))
            lines.append(f"  frames: {times}")
        if self.apdu_errors:
            lines.append("")
            lines.append("APDU errors:")
            for err, n in self.apdu_errors.most_common():
                lines.append(f"  {n:5d} {err}")
        return "\n".join(lines)
