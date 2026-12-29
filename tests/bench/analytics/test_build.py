import json
from bench import version
from bench.analytics import build, store


def test_build(tmp_path):
    src, out = tmp_path / "input", tmp_path / "output"
    src.mkdir()
    g = dict(
        status="completed",
        id="one",
        tournament_id=1,
        seed=100,
        finished_at=100,
        home_model="h",
        away_model="a",
        home_name="H",
        away_name="A",
        home_stats={},
        away_stats={},
        home_score=1,
        away_score=0,
        winner="home",
        admissible=True,
        meta={"harness": {"protocol_version": version.PROTOCOL_VERSION}},
    )
    f = src / "matches.jsonl"
    f.write_text(json.dumps(g))
    build.run("build", src, out, True)
    with store.reader(out, staged=True) as db:
        ident = store.metadata(db)["id"]
        assert len(store.get(db, "main", "overall", "rankings")["models"]) == 2
    build.run("verify", src, out, False)
    build.run("refresh", src, out, True)
    with store.reader(out) as db:
        assert store.metadata(db)["id"] == ident
    f.write_text(json.dumps(dict(g, status="archived")))
    build.run("refresh", src, out, True)
    with store.reader(out) as db:
        assert store.metadata(db)["id"] != ident
        assert not store.get(db, "main", "overall", "rankings")["models"]
