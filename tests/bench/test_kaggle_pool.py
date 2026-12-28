"""Who plays whom on Kaggle, and the ratings (bench/kaggle_pool.py)."""
import json
import zipfile

import pytest

from bench import kaggle_pool as pool
from bench import version

LLM_SEEDS = [s for s in pool.SEEDS if s != pool.SCRIPTED]


def game(home, away, winner="home", **kw):
    return {"match_id": f"{home}-{away}", "home_model": home, "away_model": away, "winner": winner,
            "home_score": int(winner == "home"), "away_score": int(winner == "away"), "turns_per_half": 4,
            "protocol": version.PROTOCOL_VERSION, **kw}


def run(model, results, winner="home"):
    """What a finished run of ``model`` adds."""
    return [game(*((model, o) if side == "home" else (o, model)), winner=winner)
            for o, side in pool.fixtures(model, results)]


@pytest.fixture
def seeded():
    """Every seed has run, and the one listed first always won."""
    results = []
    for m in LLM_SEEDS:
        for g in run(m, []):
            first = pool.SEEDS.index(g["home_model"]) < pool.SEEDS.index(g["away_model"])
            results.append({**g, "winner": "home" if first else "away"})
    return results


def test_seeds_all_play_each_other_once_at_home_and_once_away(seeded):
    pairs = [(g["home_model"], g["away_model"]) for g in seeded]
    assert len(pairs) == len(set(pairs)) and set(pairs) == {(a, b) for a in pool.SEEDS for b in pool.SEEDS if a != b}


def test_a_model_with_all_its_games_plays_nothing(seeded):
    assert all(pool.fixtures(m, seeded) == [] for m in LLM_SEEDS)
    elo, half_range = pool.rating("openai/gpt-6.2-sol", seeded)
    assert isinstance(elo, float) and isinstance(half_range, float) and half_range > 0    # Kaggle checks the types


def test_newcomer_plays_opponents_from_the_top_to_the_bottom(seeded):
    results = seeded + run("mid", seeded, "draw")
    todo = pool.fixtures("acme/new@default", results)
    names = {o for o, _ in todo}
    ranked = [r["model"] for r in pool.table(results)]
    assert len(todo) == 2 * pool.OPPONENTS and len(names) == pool.OPPONENTS
    assert {ranked[0], ranked[-1]} <= names


def test_interrupted_run_is_finished_against_the_same_opponents(seeded):
    before = pool.fixtures("new", seeded)
    results = seeded + run("new", seeded, "away")[:3]
    assert pool.fixtures("new", results)[0] == before[3]
    assert {o for o, _ in pool.fixtures("new", results)} <= {o for o, _ in before} | set(pool.SEEDS)
    done = results + run("new", results)
    assert pool.fixtures("new", done) == [] and sum("new" in (g["home_model"], g["away_model"]) for g in done) == 10


def test_opponents_kaggle_no_longer_offers_are_not_picked(seeded):
    results = seeded + run("retired", seeded)
    names = {o for o, _ in pool.fixtures("new", results, [f"x/{m}" for m in LLM_SEEDS])}
    assert "retired" not in names and len(names) == pool.OPPONENTS


def test_community_entries_are_spared_expensive_opponents(seeded):
    dear = [{**g, "home_cost": 1.7 * (g["home_model"] == "dear"), "away_cost": 1.7 * (g["away_model"] == "dear")}
            for g in run("dear", seeded)]       # it wins every game, so it is at the top
    results = seeded + dear
    assert "dear" in pool.opponents("new", results)
    entry = pool.opponents("claude-haiku-5-5+notes", results)
    assert "dear" not in entry and len(entry) == pool.OPPONENTS
    few = pool.opponents("claude-haiku-5-5+notes", results, ["x/dear", "x/gpt-6-luna"])
    assert set(few) == {"dear", "gpt-6-luna", pool.SCRIPTED}        # better than too few


@pytest.mark.parametrize("name", ["anthropic/claude-opus-5@default", "claude-opus-5-default", "claude-opus-5"])
def test_kaggles_spellings_are_one_model(name):
    assert pool.key(name) == "claude-opus-5"


def test_replays_are_added_once_and_only_if_scorable(tmp_path):
    folder = tmp_path / "out" / "1" / "replays"
    folder.mkdir(parents=True)
    for i, ok in enumerate((True, False)):
        match = {"match_id": f"g{i}", "home_model": "acme/a", "away_model": None, "home_score": 1, "away_score": 0,
                 "winner": "home", "seed": 1, "turns_per_half": 4, "git_sha": "abc", "finished_at": 5.4,
                 "meta": {"harness": {"protocol_version": version.PROTOCOL_VERSION}}, "admissible": ok,
                 "home_stats": {"cost": 0.25}, "away_stats": {}}
        with zipfile.ZipFile(folder / f"g{i}.zip", "w") as z:
            z.writestr("match.json", json.dumps(match))
    path = str(tmp_path / "results.jsonl")
    assert [r["match_id"] for r in pool.add_replays(str(tmp_path), path)] == ["g0"]
    assert pool.add_replays(str(tmp_path), path) == []
    stored, = pool.load(4, path=path)
    assert (stored["home_model"], stored["away_model"], stored["home_cost"]) == ("a", pool.SCRIPTED, 0.25)
    assert pool.load(8, path=path) == []
    assert len(pool.load(4, more=[stored, {**stored, "match_id": "new"}], path=path)) == 2     # no game twice


def test_committed_results_load():
    results = pool.load()
    assert results and len({r["match_id"] for r in results}) == len(results)
    assert pool.table(results)


def test_a_run_stops_when_the_stored_games_cannot_be_read(monkeypatch):
    """Going on without them would pay to play them all again."""
    requests = pytest.importorskip("requests")
    calls = []

    def get(url, timeout):
        calls.append(url)
        raise requests.ConnectionError("down")
    monkeypatch.setattr(requests, "get", get)
    with pytest.raises(RuntimeError, match="can't read the stored games"):
        pool.fetch("https://site.test/results", tries=3, wait=0)
    assert len(calls) == 3
