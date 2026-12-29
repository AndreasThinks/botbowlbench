import pytest
from bench.analytics import views, ratings, frontier, compare


def game(**kwargs):
    return dict(home_model="a", away_model="b", winner="draw", **kwargs)


def test_tied_bootstrap():
    boot = ratings.analyse([game()], draws=10, bootstraps=10)["bootstrap"]
    assert boot["top1"] == {"a": 0.5, "b": 0.5}
    assert boot["included"] == {"a": 10, "b": 10}


def test_filters():
    with pytest.raises(ValueError):
        ratings.analyse([game(status="archived")], draws=0, bootstraps=0)
    with pytest.raises(ValueError):
        compare.compare([], "a", "a")
    row = game(admissible=True, meta={"provider_fallback": {"home": 0, "away": 0, "other": 2}})
    assert not views.select([row], "provider_clean")
    assert views.summary([row], "provider_clean")["malformed"] == 1


def test_split_free():
    row = dict(id="a", cost=0, cost_games=8, elo=1000)
    result = frontier.frontier([row])
    assert result["paid"] == [] and result["free"] == [row]


def test_cost_wins():
    rows = [game(home_stats=dict(cost=1, uncertain_spend_calls=0)) for _ in range(4)]
    rows[0]["winner"] = "home"
    rows[1]["home_stats"]["uncertain_spend_calls"] = 2
    a, b = ratings.analyse(rows, draws=0, bootstraps=0)["models"]
    assert a["cost_per_win"] == 3 and a["cost_omitted"] == 1
    assert b["cost_per_win"] is None
