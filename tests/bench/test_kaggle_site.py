"""The site's Kaggle section: replay zips from Kaggle runs are imported, listed and replayed, apart from ratings."""
import io
import json
import os
import zipfile

import pytest


def replay_zip(m, frames_blob, timeline, events, **match):
    """A replay zip as ``save_replay`` in bench/kaggle.py writes it."""
    body = {"format": 1, "source": "kaggle", "match_id": "kaggle-test-model-1-abcd1234-home", "scored_side": "home",
            "house_model": "openai/house", "git_sha": "abc", "home_name": "Test Model", "away_name": "House team",
            "home_model": "google/test-model", "away_model": "openai/house", "seed": 1, "turns_per_half": 4,
            "started_at": 1.0, "finished_at": 2.0, "frames": len(timeline), "admissible": True,
            "home_score": m["home_score"], "away_score": m["away_score"], "winner": m["winner"], "duration": 60.0,
            "error": None, "home_stats": json.loads(m["home_stats"]), "away_stats": json.loads(m["away_stats"]),
            "meta": json.loads(m["meta"]), **match}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("match.json", json.dumps(body))
        z.writestr("frames.bin", frames_blob, zipfile.ZIP_STORED)
        z.writestr("timeline.json", json.dumps(timeline))
        z.writestr("events.jsonl", "".join(json.dumps({k: e[k] for k in ("ts", "side", "kind", "payload")}) + "\n"
                                           for e in events))
        z.writestr("transcript.jsonl.gz", b"\x1f\x8bnot-really")
    return buf.getvalue()


@pytest.fixture
def played(bench_env):
    from bench import db
    from bench.scheduler import get_bench
    from bench.storage import frames_path, load_timeline
    from bench.web import create_app
    app = create_app(start_scheduler=False)
    b = get_bench()
    m = b.next_match()
    b.play(m)
    m = db.row("SELECT * FROM matches WHERE id=?", (m["id"],))
    with open(frames_path(m["id"]), "rb") as f:
        blob = f.read()
    events = db.get_events(m["id"], limit=100000)
    return app.test_client(), m, blob, load_timeline(m["id"]), events


def test_kaggle_replay_import_and_pages(played, monkeypatch):
    c, m, blob, timeline, events = played
    data = replay_zip(m, blob, timeline, events)
    gid = "kaggle-test-model-1-abcd1234-home"
    assert c.post("/api/admin/kaggle/replays", data=data).status_code == 403
    monkeypatch.setenv("ADMIN_TOKEN", "secret")
    auth = {"Authorization": "Bearer secret"}
    r = c.post("/api/admin/kaggle/replays?task=bot-bowl&run=r1", data=data, headers=auth)
    assert r.status_code == 200 and r.json["imported"] == [gid]
    # an unscored game is kept but not listed
    bad = replay_zip(m, blob, timeline, events, match_id="kaggle-x-1-ffff0000-away", admissible=False)
    assert c.post("/api/admin/kaggle/replays", data={"a": (io.BytesIO(bad), "a.zip"),
                                                      "b": (io.BytesIO(b"nope"), "b.zip")},
                  headers=auth).json["errors"][0]["file"] == "b.zip"

    games = c.get("/api/kaggle/games").json["games"]
    assert [g["id"] for g in games] == [gid]
    g = games[0]
    assert (g["home_key"], g["away_key"], g["side"]) == ("test-model", "house", "home")
    assert (g["task"], g["run"]) == ("bot-bowl", "r1")
    assert len(c.get("/api/kaggle/games?all=1").json["games"]) == 2

    for url in ["/kaggle", f"/kaggle/{gid}", f"/api/kaggle/games/{gid}", f"/api/kaggle/games/{gid}/timeline",
                f"/api/kaggle/games/{gid}/frames/0", f"/api/kaggle/games/{gid}/replay.zip",
                f"/api/kaggle/games/{gid}/transcript"]:
        assert c.get(url).status_code == 200, url
    game = c.get(f"/api/kaggle/games/{gid}").json
    assert game["status"] == "completed" and game["frames"] == len(timeline) and game["home_name"] == "Test Model"
    tl = c.get(f"/api/kaggle/games/{gid}/timeline").json
    assert tl["frames"] == len(timeline) and tl["points"][-1]["i"] == len(timeline) - 1
    last = c.get(f"/api/kaggle/games/{gid}/frames/{len(timeline) - 1}").json
    assert last["state"]["game_over"] is True
    ev = c.get(f"/api/kaggle/games/{gid}/events").json
    assert len(ev) == min(1000, len(events)) and ev[0]["id"] == 1
    assert c.get(f"/api/kaggle/games/{gid}/events?after={len(events) - 1}").json[0]["id"] == len(events)
    page = c.get(f"/kaggle/{gid}").data.decode()
    assert f'"/api/kaggle/games/{gid}"' in page and "const KAGGLE = true" in page
    assert "const KAGGLE = false" in c.get(f"/match/{m['id']}").data.decode()

    # never mixed with the site's own games
    assert gid not in json.dumps(c.get("/api/matches").json)
    assert "test-model" not in json.dumps(c.get("/api/leaderboard").json)

    for url in ["/kaggle/nope", "/api/kaggle/games/nope", "/kaggle/..%2Fbench.db",
                f"/api/kaggle/games/{gid}/frames/99999"]:
        assert c.get(url).status_code == 404, url
    assert c.delete(f"/api/admin/kaggle/games/{gid}", headers=auth).status_code == 200
    assert c.get(f"/kaggle/{gid}").status_code == 404


def test_kaggle_import_rejects_other_files(played):
    from bench import kaggle_store
    _, m, blob, timeline, events = played
    for bad, why in [(b"PK\x03\x04junk", "readable"),
                     (replay_zip(m, blob, timeline[:-1], events), "timeline"),
                     (replay_zip(m, blob, timeline, events, source="site"), "Kaggle run"),
                     (replay_zip(m, blob, timeline, events, format=2), "format 2"),
                     (replay_zip(m, blob, timeline, events, match_id="../../etc"), "match_id")]:
        with pytest.raises(kaggle_store.ReplayError, match=why):
            kaggle_store.import_replay(bad)


def test_kaggle_import_cli_reads_the_download_layout(played, tmp_path, capsys):
    from bench import kaggle_store
    from bench.__main__ import main
    _, m, blob, timeline, events = played
    d = tmp_path / "out" / "bot-bowl" / "3" / "gemini" / "run-77" / "botbowl-data" / "replays"
    d.mkdir(parents=True)
    (d / "g.zip").write_bytes(replay_zip(m, blob, timeline, events))
    (d.parent / "other.zip").write_bytes(b"not a replay")   # outside replays/: skipped
    main(["kaggle-import", str(tmp_path / "out")])
    assert "imported" in capsys.readouterr().out
    g = kaggle_store.list_games()[0]
    assert (g["task"], g["run"]) == ("bot-bowl", "run-77")
    assert os.path.exists(kaggle_store.zip_path(g["id"]))


def test_kaggle_ratings_come_from_the_pool(played, tmp_path, monkeypatch):
    """The ratings table is the Kaggle task's own (bench/kaggle_pool.py), with names from the imported games."""
    kaggle_pool = pytest.importorskip("bench.kaggle_pool")
    from bench import kaggle_store, version
    c, m, blob, timeline, events = played
    kaggle_store.import_replay(replay_zip(m, blob, timeline, events, away_model=None, away_name=None))
    rows = [{"match_id": f"g{i}", "home_model": "test-model", "away_model": "scripted-bot", "home_score": 2,
             "away_score": i % 2, "winner": "home", "seed": 1, "turns_per_half": 4,
             "protocol": version.PROTOCOL_VERSION, "git_sha": "x", "finished_at": i, "home_cost": 0.5,
             "away_cost": 0} for i in range(3)]
    path = tmp_path / "results.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(kaggle_pool, "RESULTS", str(path))
    r = c.get("/api/kaggle/ratings").json
    assert r["games"] == 3 and [x["model"] for x in r["models"]] == ["test-model", "scripted-bot"]
    top, bot = r["models"]
    assert (top["name"], top["played"], top["wins"], top["cost"]) == ("google/test-model", 3, 3, 1.5)
    assert bot["name"] == "Bot Bowl scripted bot" and top["elo"] > bot["elo"]


def test_an_uploaded_league_game_is_rated_at_once(played, monkeypatch, tmp_path):
    from bench import kaggle_pool
    c, m, blob, timeline, events = played
    monkeypatch.setattr(kaggle_pool, "RESULTS", str(tmp_path / "none.jsonl"))
    monkeypatch.setenv("ADMIN_TOKEN", "secret")

    def upload(task, **match):
        r = c.post(f"/api/admin/kaggle/replays?task={task}", headers={"Authorization": "Bearer secret"},
                   data=replay_zip(m, blob, timeline, events, **match))
        assert r.status_code == 200
    upload("bot-bowl-vs-house-model", match_id="other-task")
    upload(kaggle_pool.TASK, match_id="unscored", admissible=False)
    assert c.get("/api/kaggle/ratings").json["models"] == [] == c.get("/api/kaggle/results").json["results"]
    upload(kaggle_pool.TASK)
    assert {x["model"] for x in c.get("/api/kaggle/ratings").json["models"]} == {"test-model", "house"}
    # what a Kaggle run reads back is what the site rated
    stored = kaggle_pool.load(4, more=c.get("/api/kaggle/results").json["results"])
    assert [r["match_id"] for r in stored] == ["kaggle-test-model-1-abcd1234-home"]
