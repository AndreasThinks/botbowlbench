from bench.analytics.views import select
from bench.analytics.compare import compare
from bench.analytics.frontier import frontier


def test_views_and_reliability_evidence():
    base = {
        "admissible": True,
        "winner": "home",
        "home_model": "a",
        "away_model": "b",
        "meta": {"provider_fallback": {"home": 0, "away": 0}},
        "home_stats": {"forced_actions": 0},
        "away_stats": {"forced_actions": 0},
    }
    missing = {**base, "meta": {}}
    inad = {**base, "admissible": False}
    assert len(select([base, missing, inad], "overall")) == 3
    assert len(select([base, missing, inad], "admissible")) == 2
    assert select([base, missing, inad], "no_intervention") == [base]
    assert select([base, missing, inad], "instrumented") == [base]
    invalids = [
        {**base, "meta": {"provider_fallback": {"home": 0.0, "away": 0}}},
        {**base, "meta": {"provider_fallback": {"home": True, "away": 0}}},
        {**base, "meta": {"provider_fallback": {"home": -1, "away": 0}}},
        {**base, "meta": {"provider_fallback": {"home": float("nan"), "away": 0}}},
    ]
    assert all(not select([m], "provider_clean") for m in invalids)
    assert len(select([base], "provider_clean")) == 1
    c = compare([base], "a", "b")
    assert c["wdl"]["wins"] == 1 and c["common"] == [] and c["contrast"] is None


def test_frontier_ties_are_retained_and_minimum_coverage_applies():
    rows = [{"id": x, "cost": 2, "elo": 100, "cost_games": 8} for x in "ab"]
    rows += [
        {"id": "c", "cost": 3, "elo": 90, "cost_games": 8},
        {"id": "d", "cost": 0, "elo": 80, "cost_games": 1},
    ]
    out = frontier(rows)
    assert all(x["frontier"] for x in out["paid"] if x["id"] in "ab")
    assert not next(x for x in out["paid"] if x["id"] == "c")["frontier"]
    assert out["free"][0]["id"] == "d"
