"""Community entries (bench/community.py): registration, the entry notebook, replay checks and verification."""
import json
import os
import shutil
import zipfile

import pytest

from bench import kaggle
from bench import kaggle_pool as pool
from bench.driver import DriverLimits, system_prompt

MODEL = "acme/model"
OPPONENTS = [f"opp{i}" for i in range(1, 6)]


def seats():
    out = {"model": {"name": "model", "provider": "scripted", "model": MODEL}}
    for o in OPPONENTS:
        out[o] = {"name": o, "provider": "random", "model": f"acme/{o}"}
    return out


def test_strategy_notes_and_no_chat_are_in_the_prompt_only_when_asked():
    plain = system_prompt("M", DriverLimits(), "home")
    assert "STRATEGY NOTES" not in plain and "send_message (max 2 per turn)" in plain
    entry = system_prompt("M", DriverLimits(max_messages_per_turn=0), "home", strategy="Always blitz the carrier.")
    assert "YOUR COACH'S STRATEGY NOTES" in entry and "Always blitz the carrier." in entry
    assert "There is no chat with your opponent" in entry and "send_message" not in entry
    assert entry.index("Always blitz") < entry.index("HOW THIS WORKS")
    with pytest.raises(ValueError):
        system_prompt("M", DriverLimits(), "home", strategy="x" * 2001)


def test_league_seeds_are_unchanged_and_a_salt_changes_them():
    assert pool.seed("a", "b") == pool.seed("b", "a")
    assert pool.seed("a", "b", "s1") != pool.seed("a", "b") != pool.seed("a", "b", "s2")
    assert pool.entry_key("google/gemini-3.8-flash", "zone") == "gemini-3.8-flash+zone"


def read_zip(path):
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("match.json")), json.loads(z.read("actions.json"))


def test_replaying_the_recorded_actions_confirms_the_score(tmp_path, monkeypatch):
    from bench import replay_check
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    r, = kaggle.play(MODEL, [("opp1", "home")], turns_per_half=2, log=lambda *_: None, seats=seats())
    match, actions = read_zip(os.path.join(tmp_path, "replays", f"{r['match_id']}.zip"))
    got = replay_check.replay(actions, match["seed"], turns_per_half=2)
    assert (got["home_score"], got["away_score"]) == (match["home_score"], match["away_score"])
    assert got["actions"] == len(actions)
    with pytest.raises(replay_check.ReplayError, match="ran out"):
        replay_check.replay(actions[:-5], match["seed"], turns_per_half=2)
    with pytest.raises(replay_check.ReplayError, match="left over"):
        replay_check.replay(actions + [None], match["seed"], turns_per_half=2)


# ---- the whole flow, with Kaggle faked ---------------------------------------------------------------------
class FakeKaggle:
    """Kaggle's copies of an entrant's notebook versions: {version: (code cells, output dir)}."""

    def __init__(self):
        self.versions = {}

    def add(self, cells, files_dir):
        self.versions[len(self.versions) + 1] = (cells, files_dir)

    def output(self, notebook, version, dest):
        if version not in self.versions:
            return None
        shutil.copytree(self.versions[version][1], dest, dirs_exist_ok=True)
        return [os.path.join(r, f) for r, _, fs in os.walk(dest) for f in fs]

    def code(self, notebook, version, dest):
        if version not in self.versions:
            return None
        return {"cells": [{"cell_type": "markdown", "source": ["# hi"]}]
                + [{"cell_type": "code", "source": [c]} for c in self.versions[version][0]]}


@pytest.fixture
def site(bench_env, monkeypatch, tmp_path):
    monkeypatch.setenv("COMMUNITY_ENTRIES", "1")
    monkeypatch.setitem(kaggle.SETTINGS, "turns_per_half", 1)     # quick games
    from bench.web import create_app
    return create_app(start_scheduler=False).test_client()


def register(c, name="zone-defence", **kw):
    r = c.post("/api/community/entries", json={"name": name, "kaggle_user": "Coach_1", "model": MODEL,
                                                "strategy": "Keep the ball carrier surrounded.", **kw})
    assert r.status_code == 200, r.json
    return r.json


def run_entry(tmp_path, entry, salt, name="run"):
    """Plays the entry's 10 games as its notebook would, and returns the output folder Kaggle would keep."""
    out = tmp_path / name
    os.environ["DATA_DIR"] = str(out / "botbowl-data")
    fixtures = [(o, s) for o in OPPONENTS for s in ("home", "away")]
    kaggle.play(MODEL, fixtures, log=lambda *_: None, seats=seats(),
                entry={"id": entry["id"], "strategy": entry["strategy"], "salt": salt})
    (out / "bot-bowl-community-entry-run_id_Run_1_acme_model.run.json").write_text(json.dumps({
        "state": "BENCHMARK_TASK_RUN_STATE_COMPLETED", "modelVersion": {"slug": MODEL},
        "taskVersion": {"name": "bot-bowl-community-entry"}}))
    return out


def notebook_cells(c, entry):
    from bench import community
    text = c.post(f"/api/community/entries/{entry['id']}/notebook", json={"token": entry["token"]}).data.decode()
    assert f'TOKEN = "{entry["token"]}"' in text and 'MODEL = "acme/model"' in text
    return community.code_cells(text)


def submit(c, entry):
    r = c.post(f"/api/community/entries/{entry['id']}/submit",
               json={"token": entry["token"], "notebook": "https://www.kaggle.com/code/coach_1/new-benchmark-task-1"})
    assert r.status_code == 200, r.json


def test_a_genuine_entry_is_verified_and_rated_apart(site, tmp_path, monkeypatch):
    from bench import community, kaggle_store
    c = site
    entry = register(c)
    data_dir = os.environ["DATA_DIR"]
    assert c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": "nope"}).status_code == 403
    salt = c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": entry["token"]}).json["salt"]
    fake = FakeKaggle()
    empty = tmp_path / "push-run"      # the run Kaggle makes on push, with its default model: stops at once
    empty.mkdir()
    fake.add(notebook_cells(c, entry), empty)
    fake.add(notebook_cells(c, entry), run_entry(tmp_path, entry, salt))
    monkeypatch.setenv("DATA_DIR", data_dir)
    submit(c, entry)
    result = community.verify(entry["id"], source=fake, league=set(OPPONENTS))
    assert result["status"] == "verified", [x for x in json.loads(result["checks"]) if not x["ok"]]
    assert result["version"] == 2
    page = c.get(f"/api/community/entries/{entry['id']}").json
    assert page["strategy"] == entry["strategy"] and len(page["game_list"]) == 10
    assert page["rating"]["played"] == 10 and page["rating"]["gain"] is None    # acme/model isn't in the league
    assert c.get("/api/community").json["entries"][0]["id"] == "zone-defence"
    assert c.get("/api/kaggle/games").json["games"] == []            # not in the league's list or ratings
    assert kaggle_store.results() == [r for r in kaggle_store.results() if "+" not in r["home_model"] + r["away_model"]]
    gid = page["game_list"][0]["id"]
    assert b"Community entries" in c.get(f"/kaggle/{gid}").data
    for url in ["/community", f"/community/{entry['id']}"]:
        assert c.get(url).status_code == 200


def test_an_edited_notebook_is_rejected(site, tmp_path, monkeypatch):
    from bench import community
    c = site
    entry = register(c)
    data_dir = os.environ["DATA_DIR"]
    salt = c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": entry["token"]}).json["salt"]
    cells = notebook_cells(c, entry)
    cells[-2] = cells[-2].replace("run = ", "run = 1 or ")
    fake = FakeKaggle()
    fake.add(cells, run_entry(tmp_path, entry, salt))
    monkeypatch.setenv("DATA_DIR", data_dir)
    submit(c, entry)
    result = community.verify(entry["id"], source=fake, league=set(OPPONENTS))
    assert result["status"] == "rejected"
    failed = [x["check"] for x in json.loads(result["checks"]) if not x["ok"]]
    assert failed == ["Notebook is the registered one, unchanged"]


def test_only_the_first_salt_counts_and_edited_scores_fail_the_replay(site, tmp_path, monkeypatch):
    from bench import community
    c = site
    entry = register(c)
    data_dir = os.environ["DATA_DIR"]
    first = c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": entry["token"]}).json["salt"]
    second = c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": entry["token"]}).json
    assert second["n"] == 2
    fake = FakeKaggle()
    fake.add(notebook_cells(c, entry), run_entry(tmp_path, entry, second["salt"], "lucky"))
    monkeypatch.setenv("DATA_DIR", data_dir)
    submit(c, entry)
    result = community.verify(entry["id"], source=fake, league=set(OPPONENTS))
    assert result["status"] == "rejected" and "first salt" in result["reason"]

    # the first salt's run, with one score edited after the game
    out = run_entry(tmp_path, entry, first, "edited")
    path = next((out / "botbowl-data" / "replays").glob("*.zip"))
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    match = json.loads(parts["match.json"])
    match["home_score"] += 3
    parts["match.json"] = json.dumps(match).encode()
    with zipfile.ZipFile(path, "w") as z:
        for n, b in parts.items():
            z.writestr(n, b)
    fake.add(notebook_cells(c, entry), out)
    monkeypatch.setenv("DATA_DIR", data_dir)
    submit(c, entry)
    result = community.verify(entry["id"], source=fake, league=set(OPPONENTS))
    failed = [x["check"] for x in json.loads(result["checks"]) if not x["ok"]]
    assert result["status"] == "rejected" and any("score confirmed by replaying" in f for f in failed)


def test_registration_rules(site, monkeypatch):
    c = site
    bad = [{"name": "X"}, {"name": "ok-name", "strategy": "see https://example.com"},
           {"name": "ok-name", "model": "not a model"}, {"name": "ok-name", "strategy": "x" * 2001}]
    for b in bad:
        r = c.post("/api/community/entries", json={"kaggle_user": "coach", "model": MODEL, "strategy": "s", **b})
        assert r.status_code == 400, b
    register(c, "first-entry")
    assert c.post("/api/community/entries", json={"name": "first-entry", "kaggle_user": "coach", "model": MODEL,
                                                  "strategy": "s"}).json["error"] == "That entry name is taken."
    entry = c.get("/api/community/entries/first-entry").json
    assert entry["strategy"] is None and "token" not in entry      # notes stay private until verified
    r = c.post("/api/community/entries/first-entry/submit", json={"token": "x", "notebook": "coach_1/nb"})
    assert r.status_code == 403
    monkeypatch.delenv("COMMUNITY_ENTRIES")
    assert c.post("/api/community/entries", json={}).status_code == 403


def test_an_entry_model_sees_its_notes_and_no_chat_tool(tmp_path, monkeypatch):
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("openai")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    real, systems = kaggle.KaggleLLM, []

    def handler(req):
        body = json.loads(req.content)
        systems.append(body["messages"][0]["content"])
        text = json.dumps({"tool": "end_turn", "arguments": {"plan": "p", "prediction": "q", "notes": "n"}})
        return httpx.Response(200, json={"id": "g", "object": "chat.completion", "created": 1, "model": MODEL,
                                         "choices": [{"index": 0, "finish_reason": "stop",
                                                      "message": {"role": "assistant", "content": text}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
    monkeypatch.setattr(kaggle, "KaggleLLM", lambda model, **kw: real(
        model, api_key="k", base_url="https://proxy.test", transport=httpx.MockTransport(handler)))
    r, = kaggle.play(MODEL, [("opp1", "home")], turns_per_half=1, log=lambda *_: None,
                     seats={"opp1": seats()["opp1"]}, entry={"id": "zone", "strategy": "Cage the ball.", "salt": "s"})
    assert r["home_model"] == "model+zone" and r["seed"] == pool.seed("model+zone", "opp1", "s")
    assert systems and all("Cage the ball." in s and '"send_message"' not in s for s in systems)
