import itertools
import math
from bench.analytics.ratings import analyse, probability_stronger


def test_basic_and_bootstrap_json_shape():
    ms = [
        dict(
            id=str(i),
            tournament_id=1,
            home_model="a",
            away_model="b",
            winner="home",
            admissible=True,
            finished_at=i,
            home_stats={"cost": 1},
            away_stats={"cost": 2},
        )
        for i in range(2)
    ]
    r = analyse(ms, draws=100, bootstraps=10)
    assert [x["id"] for x in r["models"]] == ["a", "b"]
    assert math.isclose(sum(x["top1"] for x in r["models"]), 1)
    assert r["bootstrap"]["effective_replicates"] == 10
    assert sum(x["top3"] for x in r["models"]) == 2
    assert sum(x["top5"] for x in r["models"]) == 2
    assert r["models"][0]["elo"] > r["models"][1]["elo"]


def test_pair_probability_symmetry_and_zero_variance():
    assert probability_stronger([1, 0], [[1, 0], [0, 1]], 0, 1) > 0.5
    assert probability_stronger([1, 0], [[1, 0], [0, 1]], 1, 0) < 0.5
    assert probability_stronger([1, 1], [[0, 0], [0, 0]], 0, 1) == 0.5


def test_rank_topk_sums_and_deterministic_ties():
    ids = list("abcdef")
    ms = []
    for a, b in itertools.combinations(ids, 2):
        ms.append(
            {
                "id": a + b,
                "tournament_id": 1,
                "home_model": a,
                "away_model": b,
                "winner": "draw",
                "admissible": True,
            }
        )
    result = analyse(ms, draws=1000, bootstraps=0)
    assert abs(sum(m["top1"] for m in result["models"]) - 1) < 1e-12
    assert abs(sum(m["top3"] for m in result["models"]) - 3) < 1e-12
    assert abs(sum(m["top5"] for m in result["models"]) - 5) < 1e-12
    assert [m["id"] for m in result["models"]] == ids
    assert all(m["elo"] == 1000 for m in result["models"])


def test_disconnected_pool_suppresses_cross_component_rank_and_probability():
    ms = [
        {"id": "ab", "tournament_id": 1, "home_model": "a", "away_model": "b", "winner": "home"},
        {"id": "cd", "tournament_id": 1, "home_model": "c", "away_model": "d", "winner": "home"},
    ]
    result = analyse(ms, draws=20, bootstraps=0)
    assert all(m["top1"] is None and m["rank_lo"] is None for m in result["models"])
    pairs = {(c["a"], c["b"]): c for c in result["comparisons"]}
    assert pairs[("a", "c")]["probability"] is None


def test_cost_excludes_nonfinite_and_uncertain_or_missing_counts():
    ms = []
    for i in range(8):
        ms.append(
            {
                "id": str(i),
                "tournament_id": 1,
                "home_model": "a",
                "away_model": "b",
                "winner": "home",
                "home_stats": {"cost": 1.0, "uncertain_spend_calls": 0 if i < 4 else 1},
                "away_stats": {"cost": float("inf") if i == 0 else 1.0, "uncertain_spend_calls": 0},
            }
        )
    result = analyse(ms, draws=10, bootstraps=0)
    a = next(m for m in result["models"] if m["id"] == "a")
    b = next(m for m in result["models"] if m["id"] == "b")
    assert a["cost_games"] == 4 and a["cost"] is None
    assert b["cost_games"] == 7 and b["cost"] is None


def test_bootstrap_reports_per_model_omission_counts():
    ms = [
        {"id": "ab", "tournament_id": 1, "home_model": "a", "away_model": "b", "winner": "home"},
        {"id": "cd", "tournament_id": 2, "home_model": "c", "away_model": "d", "winner": "away"},
    ]
    result = analyse(ms, draws=10, bootstraps=40)
    counts = result["bootstrap"]["omitted_counts"]
    assert set(counts) == {"a", "b", "c", "d"}
    assert any(value > 0 for value in counts.values())
    assert all(0 <= value <= 40 for value in counts.values())
