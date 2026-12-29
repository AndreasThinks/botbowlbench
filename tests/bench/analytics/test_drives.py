from bench.analytics.drives import build_drives


def test_turnover_ends_possession_not_drive_and_same_owner_loose_recovery():
    fs = [
        {
            "index": 0,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "carrier": None,
            "progress": {},
        },
        {
            "index": 1,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "carrier": {"side": "home", "x": 3, "y": 2},
            "progress": {"home": 0.2},
        },
        {
            "index": 2,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "carrier": None,
            "loose_ball": True,
            "progress": {},
        },
        {
            "index": 3,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "carrier": {"side": "home", "x": 5, "y": 2},
            "progress": {"home": 0.4},
        },
        {
            "index": 4,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "carrier": {"side": "away", "x": 7, "y": 2},
            "progress": {"away": 0.6},
        },
        {
            "index": 5,
            "half": 1,
            "score": {"home": 0, "away": 1},
            "receiver": "home",
            "carrier": None,
            "scoring_side": "away",
            "progress": {},
        },
    ]
    drives = build_drives(fs, {"home_score": 0, "away_score": 1})["drives"]
    assert len(drives) == 1
    assert drives[0]["side"] == "home"
    assert drives[0]["start"] == 0
    assert drives[0]["reason"] == "defensive_score"
    assert [p["side"] for p in drives[0]["possessions"]] == ["home", "away"]
    assert drives[0]["possessions"][0]["recoveries"] == 1
    assert drives[0]["possessions"][0]["end"] < drives[0]["possessions"][1]["start"]
    assert drives[0]["possessions"][0]["losses"] == 1
    assert drives[0]["possessions"][1]["takeaways"] == 1


def test_ambiguous_carrier_censors_possession_and_does_not_infer_transfer():
    fs = [
        {
            "index": 0,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "drive_key": [1, "K", "H"],
            "carrier": {"side": "home"},
            "progress": {"home": 0.3},
        },
        {
            "index": 1,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "drive_key": [1, "K", "H"],
            "carrier": None,
            "carrier_ambiguous": True,
            "progress": {},
        },
        {
            "index": 2,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "drive_key": [1, "K", "H"],
            "carrier": {"side": "away"},
            "progress": {"away": 0.4},
        },
    ]
    d = build_drives(fs)["drives"][0]
    assert d["ambiguous_control"] is True
    assert d["possessions"][0]["reason"] == "censored"
    assert d["possessions"][0]["losses"] == 0
    assert d["possessions"][1]["takeaways"] == 0


def test_gap_censors_without_reopening_same_drive_key():
    fs = [
        {
            "index": 0,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "drive_key": [1, "K", "H"],
            "carrier": {"side": "home"},
            "progress": {"home": 0.1},
        },
        {
            "index": 3,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "drive_key": [1, "K", "H"],
            "carrier": {"side": "home"},
            "progress": {"home": 0.4},
        },
    ]
    drives = build_drives(fs)["drives"]
    assert len(drives) == 1
    assert drives[0]["reason"] == "censored"


def test_score_change_is_credited_once_and_does_not_create_a_phantom_drive():
    fs = [
        {
            "index": 0,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "drive_key": [1, "K", "H"],
            "carrier": None,
            "progress": {},
        },
        {
            "index": 1,
            "half": 1,
            "score": {"home": 0, "away": 0},
            "receiver": "home",
            "drive_key": [1, "K", "H"],
            "carrier": {"side": "home", "x": 3},
            "progress": {"home": 0.8},
        },
        {
            "index": 2,
            "half": 1,
            "score": {"home": 1, "away": 0},
            "receiver": "home",
            "drive_key": [1, "K", "H"],
            "carrier": {"side": "home", "x": 1},
            "progress": {"home": 1.0},
        },
    ]
    # Final whistle can retain both the old receiver and the scoring carrier.
    fs.append(dict(fs[-1], index=3, phase="over"))
    drives = build_drives(fs, {"home_score": 1, "away_score": 0})["drives"]
    assert len(drives) == 1
    assert drives[0]["start"] == 0
    assert drives[0]["score_change"] == {"home": 1, "away": 0}
    assert drives[0]["reason"] == "touchdown"
    assert drives[0]["start_progress"] == 0.8
    assert drives[0]["entry_progress"] == 0.8
    assert drives[0]["end_progress"] == 1.0
    assert drives[0]["peak_progress"] == 1.0
    assert abs(drives[0]["possessions"][0]["progression"] - 0.2) < 1e-12
