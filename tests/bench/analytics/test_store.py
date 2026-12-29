import sqlite3
import pytest
from bench.analytics import store


def test_promotion(tmp_path):
    db = store.open_stage(tmp_path, True)
    store.save(db, "main", "a", "hash1", {"home": {}, "away": {}, "issues": [], "drives": []})
    db.close()
    db = store.open_stage(tmp_path, True)
    assert store.lookup(db, "main", "a", "hash1")["home"] == {}
    assert store.lookup(db, "main", "a", "hash2") is None
    with pytest.raises(ValueError):
        store.publish(tmp_path)
    store.finish(db, {"id": "a" * 64})
    db.close()
    store.publish(tmp_path)
    with store.reader(tmp_path) as conn:
        assert store.metadata(conn)["id"] == "a" * 64
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("delete from evidence")


def test_rollback_while_reader_open(tmp_path):
    def promote(key):
        db = store.open_stage(tmp_path, True)
        store.finish(db, {"id": key * 64})
        db.close()
        store.publish(tmp_path)

    promote("a")
    with store.reader(tmp_path) as old:
        promote("b")
        assert store.metadata(old)["id"] == "a" * 64
        with store.reader(tmp_path) as new:
            assert store.metadata(new)["id"] == "b" * 64
    store.point(tmp_path, "a" * 64)
    with store.reader(tmp_path) as restored:
        assert store.metadata(restored)["id"] == "a" * 64


def test_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        with store.reader(tmp_path):
            pass
