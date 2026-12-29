from pathlib import Path
import json
import os

import pytest

from bench.analytics import source
from bench.analytics.football import analyse

ROOT = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def evidence():
    root = os.getenv("BOTBOWL_ANALYTICS_EVIDENCE")
    if not root:
        pytest.skip("set BOTBOWL_ANALYTICS_EVIDENCE for the offline archive checks")
    return Path(root)


@pytest.mark.parametrize("control", [False, True])
def test_portable_replay_contract(control):
    from bench.analytics.football import DEFINITIONS

    frames = []
    for i in range(3):
        pos = {"x": 3 - i, "y": 2}
        frames.append(
            {
                "state": {
                    "half": 2,
                    "round": 4,
                    "game_over": i == 2,
                    "receiving_this_drive": "H",
                    "kicking_this_drive": "A",
                    "home_team": {
                        "team_id": "H",
                        "players_by_id": {"h": {"position": pos}},
                        "state": {"score": int(control and i > 0)},
                    },
                    "away_team": {"team_id": "A", "state": {"score": 0}},
                    "pitch": {"balls": [{"position": pos, "is_carried": control}], "board": [[None] * 18] * 11},
                }
            }
        )
    result = analyse(iter(frames), {"home_score": int(control), "away_score": 0, "status": "completed"})
    assert len(result["drives"]) == 1
    assert result["drives"][0]["score_change"]["home"] == int(control)
    for side in ("home", "away"):
        assert set(result[side]) == set(DEFINITIONS)
        if not control:
            assert result[side]["defensive_stops"]["status"] == "missing"
    json.dumps(result, allow_nan=False)


def test_empty_evidence_is_missing_not_a_zero_score_reconciliation():
    result = analyse([], {"home_score": 0, "away_score": 0, "status": "completed"})
    assert "score_reconciliation" not in result["issues"]
    assert result["home"]["drive_conversion"]["status"] == "missing"
    assert result["home"]["defensive_stops"]["status"] == "missing"
    assert result["home"]["defensive_score_count"]["status"] == "missing"


def test_censored_drive_has_no_conversion_denominator():
    frames = [
        {
            "index": 0,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "carrier": {"side": "home", "x": 3, "y": 2},
            "progress": {"home": 0.2},
        },
        {
            "index": 1,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "carrier": {"side": "home", "x": 5, "y": 2},
            "progress": {"home": 0.4},
        },
    ]
    result = analyse(frames, {"home_score": 0, "away_score": 0})
    assert result["home"]["drive_conversion"]["den"] == 0
    assert result["home"]["drive_conversion"]["value"] is None
    assert result["drives"][0]["reason"] == "censored"
    assert "censored_drive" in result["issues"]


def test_real_unavailable_game_does_not_turn_absent_control_into_a_stop(evidence):
    rows = source.rows(evidence)
    match = next(m for m in rows["main"] if m["id"] == "0f168e97-b81b-4f66-a243-5a34777034eb")
    blob, _, _, _ = source.evidence(evidence, match)
    result = analyse(source.decode(blob), match)
    assert result["home"]["defensive_stops"]["status"] == "missing"
    assert result["away"]["defensive_stops"]["status"] == "missing"


def test_turn_end_control_shares_use_known_observations_and_report_unknown_coverage():
    fs = [
        {
            "index": 0,
            "half": 1,
            "round": 1,
            "team_turn": {"home": 1, "away": 0},
            "receiver": "home",
            "carrier": {"side": "home"},
            "progress": {},
        },
        {
            "index": 1,
            "half": 1,
            "round": 1,
            "team_turn": {"home": 2, "away": 0},
            "receiver": "home",
            "carrier": None,
            "loose_ball": True,
            "progress": {},
        },
        {
            "index": 2,
            "half": 1,
            "round": 1,
            "team_turn": {"home": 2, "away": 1},
            "receiver": "home",
            "carrier": None,
            "progress": {},
        },
        {
            "index": 3,
            "half": 1,
            "round": 1,
            "team_turn": {"home": 2, "away": 2},
            "receiver": "home",
            "carrier": None,
            "progress": {},
        },
    ]
    result = analyse(fs, {"home_score": 0, "away_score": 0})
    assert result["home"]["turn_end_home_control"]["den"] == 2
    assert result["home"]["turn_end_home_control"]["value"] == 0.5
    assert result["home"]["turn_end_loose_ball"]["value"] == 0.5
    assert result["home"]["turn_end_unknown"]["den"] == 3
    assert result["home"]["turn_end_unknown"]["value"] == 1 / 3


def test_definitions_cover_every_emitted_metric_and_output_is_json_safe(evidence):
    from bench.analytics.football import DEFINITIONS

    rows = source.rows(evidence)
    match = next(m for m in rows["main"] if m["id"].startswith("8af8dc22"))
    blob, _, _, _ = source.evidence(evidence, match)
    result = analyse(source.decode(blob), match)
    for side in ("home", "away"):
        assert set(result[side]) == set(DEFINITIONS)
        for metric in result[side].values():
            assert set(metric) == {"num", "den", "value", "status", "unit", "reason"}
    json.dumps(result, allow_nan=False)


def test_kaggle_40_frame_archives_reconcile_final_scores(evidence):
    rows = source.rows(evidence)
    assert len(rows["kaggle"]) == 40
    for match in rows["kaggle"]:
        blob, _, _, _ = source.evidence(evidence, match)
        result = analyse(source.decode(blob), match)
        assert "score_reconciliation" not in result["issues"], match["id"]
        assert sum(d.get("score_change", {}).get("home", 0) for d in result["drives"]) == match["home_score"], match[
            "id"
        ]
        assert sum(d.get("score_change", {}).get("away", 0) for d in result["drives"]) == match["away_score"], match[
            "id"
        ]


def test_analysis_accepts_real_raw_frames_and_reconciles_annotated_score(evidence):
    rows = source.rows(evidence)
    dev = json.loads((ROOT / "annotations.json").read_text())[:8]
    assert len(dev) == 8
    assert all(a["split"] == "review" for a in dev)
    for ann in dev:
        match = next(m for m in rows["main"] if m["id"] == ann["id"])
        blob, _, _, _ = source.evidence(evidence, match)
        result = analyse(source.decode(blob), match)
        assert sum(d.get("score_change", {}).get("home", 0) for d in result["drives"]) == match["home_score"]
        assert sum(d.get("score_change", {}).get("away", 0) for d in result["drives"]) == match["away_score"]
        assert result["drives"]
        if ann["id"] == "8af8dc22-4093-42d5-8cd1-c8160571c63a":
            opening = result["drives"][0]
            assert opening["first_control_frame"] == 17
            assert sum(p["recoveries"] for p in opening["possessions"]) == 1
            assert sum(p["takeaways"] for p in opening["possessions"]) == 2
