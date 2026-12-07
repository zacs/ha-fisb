from __future__ import annotations

import json
from collections import Counter

import pytest

from fisb_server.ingest import DOWNLINK, file_lines
from fisb_server.survey import Survey

from helpers import FA_SAMPLE, TG30, make_uplink, uplink_line


def _survey(path) -> Survey:
    survey = Survey()
    for line in file_lines([path]):
        survey.add_line(line)
    return survey


@pytest.fixture(scope="module")
def tg30() -> Survey:
    return _survey(TG30)


def test_tg30_counts(tg30: Survey) -> None:
    assert tg30.uplinks == 963
    assert tg30.malformed_uplinks == 0
    assert dict(tg30.frame_types) == {0: 6169, 14: 17, 15: 46}
    assert tg30.service_status_frames == 46
    assert tg30.products[63] == 898
    assert tg30.products[64] == 1087
    assert tg30.products[413] == 1254
    assert tg30.text_kinds["METAR"] == 873
    assert tg30.text_kinds["TAF"] + tg30.text_kinds["TAF.AMD"] + tg30.text_kinds["TAF COR"] == 121
    assert not tg30.apdu_errors


def test_tg30_station(tg30: Survey) -> None:
    (station,) = tg30.stations.values()
    assert station.latitude == pytest.approx(40.0383, abs=1e-4)
    assert station.tisb_site_id == 12
    assert station.uplinks == 963
    assert station.mean_rssi == pytest.approx(-33.7, abs=0.05)


def test_tg30_radar_cadence_and_reach(tg30: Survey) -> None:
    assert sorted(tg30.frame_times[63]) == ["08:52", "08:54", "08:56", "08:58"]
    assert tg30.cadence_minutes(63) == 2
    assert tg30.cadence_minutes(64) is None  # one CONUS frame only
    assert 190 <= tg30.reach_nm(63) <= 220
    assert dict(tg30.block_scales) == {
        (63, 0): 898,
        (64, 1): 1087,
        (70, 1): 369,
        (71, 1): 117,
        (84, 0): 714,
        (90, 1): 440,
        (91, 1): 220,
        (103, 0): 100,
    }


def test_fa_sample() -> None:
    survey = _survey(FA_SAMPLE)
    assert survey.uplinks == 704
    assert survey.downlinks_dropped == 0  # the fixture holds uplinks only
    assert survey.products[63] == 200
    assert survey.products[413] == 224


def test_downlinks_are_counted_and_nothing_else() -> None:
    survey = Survey()
    assert survey.add_line("-00a66ef135445d525a0c0519119021204800;rs=1;\n") is DOWNLINK
    assert survey.downlinks_dropped == 1
    assert survey.uplinks == 0
    assert survey.stations == {}
    assert "00a66e" not in json.dumps(survey.to_dict())


def test_cadence_wraps_midnight() -> None:
    survey = Survey()
    survey.frame_times[63] = Counter({"23:58": 1, "00:00": 1, "00:02": 1})
    assert survey.cadence_minutes(63) == 2


def test_uplink_without_app_data() -> None:
    survey = Survey()
    survey.add_line(uplink_line(make_uplink(app_data_valid=False), t=100.0))
    assert survey.uplinks == 1
    assert survey.uplinks_without_app_data == 1
    assert survey.first_time == survey.last_time == 100.0


def test_outputs_are_serialisable(tg30: Survey) -> None:
    data = json.loads(json.dumps(tg30.to_dict()))
    assert data["products"]["63"] == 898
    line = tg30.summary_line()
    assert line.startswith("uplinks=963 ")
    assert "station[40.04,-86.26 site=12~medium n=963" in line
    report = tg30.report()
    assert "NEXRAD regional (63): 4 frame times, median cadence 2 min" in report
    assert "Aircraft downlinks dropped (not decoded): 0" in report
