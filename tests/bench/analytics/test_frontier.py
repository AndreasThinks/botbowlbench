from bench.analytics.frontier import frontier


def test_frontier_requires_eight_cost_observations():
    out = frontier(
        [
            {"id": "a", "cost": 1, "elo": 1, "cost_games": 7},
            {"id": "b", "cost": 0, "elo": 1, "cost_games": 1},
        ]
    )
    assert out["paid"] == [] and out["free"][0]["id"] == "b" and out["omitted"] == 1
    bad = frontier(
        [
            {"id": "nan", "cost": float("nan"), "elo": 1, "cost_games": 8},
            {"id": "inf", "cost": 1, "elo": float("inf"), "cost_games": 8},
        ]
    )
    assert bad["paid"] == [] and bad["omitted"] == 2
