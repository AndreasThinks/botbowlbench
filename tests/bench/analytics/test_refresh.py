import json
import time
import sqlite3
from types import SimpleNamespace

from bench.analytics import refresh


def test_fingerprint_tracks_size_mtime_and_rows(tmp_path):
    (tmp_path / "matches.jsonl").write_text('{"id":"a","status":"completed"}\n')
    first = refresh.fingerprint(tmp_path)
    assert refresh.fingerprint(tmp_path) == first
    time.sleep(0.002)
    (tmp_path / "matches.jsonl").write_text('{"id":"a","status":"completed"}\n\n')
    assert refresh.fingerprint(tmp_path) != first


def test_status_is_safe_and_atomic(tmp_path):
    out = tmp_path / "analytics"
    result = refresh.write_status(
        out, stale=True, cutoff=100, duration=2.5, free_bytes=4096, now=200, error="secret token"
    )
    data = json.loads((out / "status.json").read_text())
    assert data == result
    assert data["stale"] is True and data["lag_seconds"] == 100
    assert data["duration_seconds"] == 2.5 and data["free_bytes"] == 4096
    assert "secret" not in (out / "status.json").read_text()
    assert not (out / "status.tmp").exists()


def test_run_skips_same_fingerprint(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "matches.jsonl").write_text("")
    out = tmp_path / "out"
    from bench.analytics import store

    db = store.open_stage(out, False)
    store.finish(db, {"id": "a" * 64, "cutoff": "1970-01-01T00:02:03+00:00"})
    db.close()
    store.publish(out)
    refresh.write_status(
        out,
        stale=False,
        cutoff=123,
        duration=1,
        free_bytes=999,
        fingerprint=refresh.fingerprint(source),
        now=124,
    )
    monkeypatch.setattr(refresh, "idle", lambda _: True)
    monkeypatch.setattr(refresh, "launch", lambda *a: (_ for _ in ()).throw(AssertionError("launched")))
    result = refresh.run(source, out)
    assert result["skipped"] is True


def test_launch(monkeypatch, tmp_path):
    called = {}

    def invoke(cmd, **kwargs):
        called.update(cmd=cmd, **kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setenv("OPENROUTER_API_KEY", "not-for-child")
    monkeypatch.setattr(refresh.subprocess, "run", invoke)
    assert refresh.launch(tmp_path, tmp_path.parent / "example") == 0
    assert "bench.analytics" in called["cmd"] and "refresh" in called["cmd"]
    assert "preexec_fn" not in called
    assert "OPENROUTER_API_KEY" not in called["env"]
    assert called["env"]["OPENBLAS_NUM_THREADS"] == "1"


def test_queued_not_idle(tmp_path):
    with sqlite3.connect(tmp_path / "bench.db") as db:
        db.execute("create table matches (status text)")
        db.execute("insert into matches values ('queued')")
    assert not refresh.idle(tmp_path)


def test_only_held_queue_is_idle(tmp_path):
    with sqlite3.connect(tmp_path / "bench.db") as db:
        db.execute("create table matches(status text, home_model text, away_model text)")
        db.execute("create table health_holds(model_id text, status text)")
        db.execute("insert into health_holds values ('k','active')")
        db.execute("insert into matches values ('queued','a','k'), ('queued','k','b')")
        db.commit()
        assert refresh.idle(tmp_path)
        for status, home, away in [("running", "a", "k"), ("pending", "k", "b"), ("queued", "a", "b")]:
            db.execute("insert into matches values (?,?,?)", (status, home, away))
            db.commit()
            assert not refresh.idle(tmp_path)
            db.execute("delete from matches where rowid=3")
        db.execute("update health_holds set status='released'")
        db.commit()
        assert not refresh.idle(tmp_path)


def test_no_pointer_never_success(tmp_path, monkeypatch):
    source = tmp_path / "src"
    source.mkdir()
    (source / "matches.jsonl").write_text("")
    monkeypatch.setattr(refresh, "launch", lambda *a: 0)
    assert refresh.run(source, tmp_path / "out")["stale"]
