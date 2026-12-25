"""When the auto-add workflow runs a new Kaggle model (bench/kaggle_auto.py)."""
import datetime as dt

import pytest

from bench import kaggle_auto as auto
from bench import kaggle_pool as pool
from tests.bench import test_kaggle_pool as pool_tests
from tests.bench.test_kaggle_pool import game, run

NOW = dt.datetime(2026, 12, 23, 16, tzinfo=dt.timezone.utc)
FRESH = {"daily": 10.0, "monthly": 90.0}
LISTED = {"known": ["claude-opus-5-5", "gpt-6.3-astra"], "skip": ["grok-9"]}
OFFERED = [s for s in pool.SEEDS if s != pool.SCRIPTED] + ["claude-opus-5-5-default", "gpt-6.3-astra", "grok-9"]


@pytest.fixture
def seeded():
    return pool_tests.seeded.__wrapped__()


def decide(results, offered=OFFERED, runs=(), quota=FRESH, now=NOW):
    return auto.decide(offered, results, list(runs), quota, LISTED, now)


def played(model, results, cost=0.1, when=NOW - dt.timedelta(days=1), n=None):
    games = run(model, results)[:n]
    return [{**g, "home_cost": cost, "away_cost": cost, "finished_at": when.timestamp()} for g in games]


def test_known_and_skipped_models_are_left_alone(seeded):
    assert decide(seeded)["action"] == "wait" and decide(seeded)["reason"] == "no new models on Kaggle"


def test_a_new_model_runs_on_a_fresh_quota_by_its_kaggle_slug(seeded):
    d = decide(seeded, OFFERED + ["acme-9-default", "zeta-1"])
    assert (d["action"], d["model"], d["slug"]) == ("run", "acme-9", "acme-9-default")
    assert any("zeta-1" in n for n in d["notes"])


@pytest.mark.parametrize("quota", [{"daily": 6.0, "monthly": 90.0}, {"daily": 10.0, "monthly": 15.0}])
def test_no_run_without_enough_quota(seeded, quota):
    d = decide(seeded, OFFERED + ["acme-9"], quota=quota)
    assert (d["action"], d["model"]) == ("wait", "acme-9")


def test_no_run_while_another_is_going_or_its_games_are_on_their_way(seeded):
    offered = OFFERED + ["acme-9"]
    assert decide(seeded, offered, [{"model": "gpt-6.2-sol", "state": "running", "ended": None}])["action"] == "wait"
    just = [{"model": "gpt-6.2-sol", "state": "completed", "ended": NOW - dt.timedelta(minutes=5)}]
    assert decide(seeded, offered, just)["action"] == "wait"
    earlier = [{"model": "gpt-6.2-sol", "state": "completed", "ended": NOW - dt.timedelta(hours=3)}]
    assert decide(seeded, offered, earlier)["action"] == "run"


def test_a_started_model_finishes_before_a_new_one(seeded):
    results = seeded + played("acme-9", seeded, n=4)
    d = decide(results, OFFERED + ["acme-9", "zeta-1"])
    assert (d["action"], d["model"]) == ("run", "acme-9") and "6 left" in d["reason"]
    done = seeded + played("acme-9", seeded)
    assert decide(done, OFFERED + ["acme-9", "zeta-1"])["model"] == "zeta-1"


def test_an_expensive_model_is_parked_before_it_spends_more(seeded):
    results = seeded + played("acme-9", seeded, cost=2.0, n=4)
    d = decide(results, OFFERED + ["acme-9"])
    assert (d["action"], d["model"]) == ("park", "acme-9") and "$25" in d["reason"]


def test_a_model_whose_runs_add_no_games_is_parked_or_left_out(seeded):
    fail = {"model": "acme-9-default", "state": "errored", "ended": NOW - dt.timedelta(days=1),
            "started": NOW - dt.timedelta(days=1, hours=1)}
    assert decide(seeded, OFFERED + ["acme-9-default"], [fail])["action"] == "run"
    d = decide(seeded, OFFERED + ["acme-9-default"], [fail, fail])
    assert d["action"] == "wait" and any("acme-9" in n for n in d["notes"])
    # a run cut short by the quota after some games doesn't count as failed
    results = seeded + played("acme-9", seeded, n=3, when=NOW - dt.timedelta(days=3))
    cut = {**fail, "started": NOW - dt.timedelta(days=4)}
    assert decide(results, OFFERED + ["acme-9-default"], [cut, cut])["action"] == "run"
    assert decide(results, OFFERED + ["acme-9-default"], [fail, fail])["action"] == "park"


def test_at_most_four_new_models_a_month(seeded):
    results = list(seeded)
    for m in ["a-1", "b-1", "c-1", "d-1"]:
        results += played(m, results, when=NOW - dt.timedelta(days=2))
    offered = OFFERED + ["a-1", "b-1", "c-1", "d-1", "e-1"]
    assert decide(results, offered)["action"] == "wait"
    assert decide(results, offered, now=NOW + dt.timedelta(days=10))["model"] == "e-1"


def test_cost_estimate_uses_each_sides_average():
    results = [game("new", "a", home_cost=1.0, away_cost=0.5)]
    assert auto.cost_estimate("new", results, [("a", "away"), ("b", "home")]) == 1.5 + 1.5 + 2.0
    assert auto.cost_estimate("other", results, [("a", "home")]) is None


def errored(model, ago, lasted):
    ended = NOW - ago
    return {"model": model, "state": "errored", "started": ended - lasted, "ended": ended}


DAY, HOUR, SECONDS = dt.timedelta(days=1), dt.timedelta(hours=1), dt.timedelta(seconds=20)


def test_a_known_model_run_by_hand_is_finished(seeded):
    results = seeded + played("gpt-6.3-astra", seeded, cost=0.8, n=2, when=NOW - 2 * DAY)
    cut = [errored("gpt-6.3-astra", 2 * DAY - HOUR, 3 * HOUR)]
    d = decide(results, OFFERED + ["zeta-1"], cut)
    assert (d["action"], d["model"]) == ("run", "gpt-6.3-astra") and "8 left" in d["reason"]
    assert decide(results, runs=cut, quota={"daily": 3.0, "monthly": 90.0})["action"] == "wait"


def test_a_model_kaggle_refuses_at_once_gets_a_try_a_day(seeded):
    refused = errored("gpt-6.3-astra", 2 * DAY, SECONDS)
    d = decide(seeded, OFFERED + ["zeta-1"], [refused])
    assert (d["action"], d["model"]) == ("run", "gpt-6.3-astra")
    # tried again just now: other models go on meanwhile
    d = decide(seeded, OFFERED + ["zeta-1"], [refused, errored("gpt-6.3-astra", HOUR, SECONDS)])
    assert (d["action"], d["model"]) == ("run", "zeta-1") and "gpt-6.3-astra" in d["notes"][0]
    assert decide(seeded, runs=[refused] * 6)["model"] == "gpt-6.3-astra"
    assert decide(seeded, runs=[refused] * 7)["action"] == "wait"


def test_a_skipped_model_stays_out_even_with_games(seeded):
    results = seeded + played("grok-9", seeded, n=2)
    assert decide(results, runs=[errored("grok-9", DAY, HOUR)])["action"] == "wait"


def test_models_run_by_hand_dont_use_up_the_months_new_ones(seeded):
    results = list(seeded)
    for m in ["a-1", "b-1", "c-1", "gpt-6.3-astra"]:
        results += played(m, results, when=NOW - 2 * DAY)
    assert decide(results, OFFERED + ["a-1", "b-1", "c-1", "e-1"])["model"] == "e-1"
