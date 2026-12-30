import json
import zlib
from io import BytesIO
from types import SimpleNamespace
from threading import Lock
from urllib.parse import urlsplit

from PIL import Image

from bench import db, storage
from bench.link_cards import select


def point(i, away=0, home=0):
    return dict(ts=1798626417 + i, hs=home, **{"as": away}, half=2, ht=3, at=3, side="away")


def test_incidents():
    from bench.link_cards import incident

    plays = [{"side": "home", "payload": json.dumps({"lines": [{"k": "turnover"}], "frame": 20})}]
    assert incident(23, plays) == (20, "home", "Turnover")
    assert incident(32, plays) is None and incident(19, plays) is None


def test_decisions():
    timeline = [point(i) for i in range(9)] + [point(9, 1)]
    game = {"status": "running"}
    info, indexes = select(game, timeline)
    assert info["kind"] == "finish" and indexes[-1] == 9 and len(set(indexes)) == 3
    assert "LIVE AT 10:27 UTC" in info["stamp"] and "30 DEC" in info["stamp"]
    assert info["side"] == "away" and info["away_score"] == 1
    later = timeline + [point(i, 1) for i in range(10, 60)]
    assert select(game, later)[0]["kind"] == "scoreboard"
    final = dict(status="completed", away_score=1, home_score=0)
    info, indexes = select(final, later)
    assert info["kind"] == "finish" and indexes[-1] == 9 and "FULL TIME" in info["stamp"]
    assert select(final, [point(0, 0, 1), point(1, 1, 1), point(2, 2, 1)])[0]["kind"] == "scoreboard"
    assert (
        select(dict(final, away_score=2, home_score=1), [point(0, 0, 1), point(1, 1, 1), point(2, 2, 1)])[0]["kind"]
        == "report"
    )
    assert select(dict(status="error"), timeline)[0]["stamp"] != "FULL TIME"
    assert "LIVE" not in select(game, [])[0]["stamp"]


def test_link_metadata(bench_env, monkeypatch):
    from bench.scheduler import get_bench
    from bench.web import create_app

    client = create_app(start_scheduler=False).test_client()
    bench = get_bench()
    mid = bench.next_match()["id"]
    path = "/match/" + mid

    def meta(url):
        import re

        html = client.get(url, headers={"Host": "evil.example"}).get_data(as_text=True)
        tags = dict(re.findall(r'<meta (?:property|name)="([^"]+)" content="([^"]+)"', html))
        assert tags["twitter:card"] == "summary_large_image"
        assert tags["twitter:image"] == tags["og:image"] and tags["og:image"].startswith("https://botbowlbench.com/")
        assert tags["og:url"] == "https://botbowlbench.com" + url
        return tags

    def fetch(tags):
        response = client.get(urlsplit(tags["og:image"]).path)
        assert response.status_code == 200 and response.mimetype == "image/jpeg"
        assert Image.open(BytesIO(response.data)).size == (1200, 630)
        assert len(response.data) < 1000000
        return response.data

    monkeypatch.delenv("BOTBOWL_SITE", raising=False)
    assert client.get("/match/not-here").status_code == 404
    fetch(meta("/"))
    tl = [point(i) for i in range(4)]

    def blob(i):
        team = {"state": {"turn": 3, "score": 0}, "players_by_id": {}}
        state = {
            "half": 2,
            "pitch": {"balls": []},
            "home_team": team,
            "away_team": dict(team, state={"turn": 3, "score": i}),
        }
        return zlib.compress(json.dumps({"state": state, "arena": {"board": [[None] * 18] * 11}}).encode())

    frames = [blob(0)] * 4
    runner = SimpleNamespace(session=SimpleNamespace(lock=Lock(), timeline=tl, frames=frames))
    monkeypatch.setitem(bench.live, mid, runner)
    db.execute("UPDATE matches SET status='running' WHERE id=?", (mid,))
    before = meta(path)
    assert meta("/")["og:image"] == before["og:image"]
    pic = fetch(before)
    frames.append(blob(1))
    tl.append(point(4, 1))
    goal = meta(path)
    assert goal["og:image"] != before["og:image"] and fetch(goal) != pic
    assert fetch(before) == pic
    del bench.live[mid]
    storage.save_frames(mid, frames, tl)
    db.execute("UPDATE matches SET status='completed',away_score=1,home_score=0,frames=5 WHERE id=?", (mid,))
    end = meta(path)
    assert "LIVE" not in end["og:title"] and end["og:image"] != goal["og:image"]
    fetch(end)
    assert client.get("/preview/not-here/abc.jpg").status_code == 404
