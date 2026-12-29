import os
from bench.analytics import tools, refresh, build, store


def reply(key):
    return dict(
        type="llm_call",
        side="home",
        episode="one",
        response={"message": {"tool_calls": [{"id": key, "function": {"name": "move"}}]}},
    )


def feedback(key, ok):
    return dict(type="tool", side="home", episode="one", call_id=key, ok=ok)


def test_feedback_must_precede_recovery():
    result = tools.analyse(
        [reply("a"), reply("b"), feedback("a", False), feedback("b", True), {"type": "result"}], {}
    )
    assert result["home"]["immediate_recovery"]["den"] == 0
    result = tools.analyse(
        [reply("a"), feedback("a", False), reply("b"), feedback("b", True), {"type": "result"}], {}
    )
    assert result["home"]["unresolved_at_turn_end"]["value"] == 0


def test_missing_call_ids():
    result = tools.analyse([reply(None), feedback(None, True)], {})
    assert result["join_audit"]["home"]["unmatched_calls"] == 1
    assert result["join_audit"]["unmatched_tool_results"] == 1


def test_replacement(tmp_path):
    folder = tmp_path / "frames"
    folder.mkdir()
    f = folder / "m.frames"
    f.write_bytes(b"abc")
    before = f.stat()
    key = refresh.fingerprint(tmp_path)
    f.write_bytes(b"def")
    os.utime(f, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert refresh.fingerprint(tmp_path) != key


def test_optional_kaggle_coverage():
    build.require_evidence(
        dict(
            counts={"main": {"overall": 1}, "kaggle": {"overall": 4}},
            coverage={
                "main": {"frames/ok": 1, "transcript/ok": 1},
                "kaggle": {"frames/missing": 4, "transcript/missing": 4},
            },
        )
    )


def test_open_reader_survives_cleanup(tmp_path):
    def publish(ch):
        db = store.open_stage(tmp_path, True)
        store.finish(db, {"id": ch * 64})
        db.close()
        store.publish(tmp_path)

    publish("a")
    with store.reader(tmp_path) as old:
        publish("b")
        publish("c")
        assert store.metadata(old)["id"] == "a" * 64
