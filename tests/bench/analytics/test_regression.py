from pathlib import Path
import pytest
from bench.analytics import build, source
from bench.analytics import __main__ as cli


def test_dictionary():
    from bench.analytics.dictionary import dictionary

    assert dictionary({"risk_order_v2": "rate"})["risk_order_v2"]["definition"]
    with pytest.raises(ValueError):
        dictionary({"unknown_metric": "count"})


def test_isolate_paths():
    root = Path("/data")
    assert cli.allowed(root, root / "analytics", "refresh")
    assert not cli.allowed(root, root / "frames", "refresh")
    assert not cli.allowed(root, root / "analytics", "audit")
    assert not cli.allowed(root, root, "refresh")
    assert not cli.allowed(root, Path("/"), "build")


def test_bad_evidence_is_local(tmp_path):
    game = dict(id="example", pool="main")
    path = source.paths(tmp_path, game)[0]
    path.parent.mkdir()
    path.write_bytes(b"bad")
    hashes = source.evidence(tmp_path, game)[-1]
    result = build.analyse_one(tmp_path, game, dict(hashes=hashes))
    assert result["coverage"]["frames"] == "invalid"
    assert result["coverage"]["transcript"] == "missing"
    assert not result["drives"]


def test_guard_incomplete_generation():
    meta = dict(counts={"main": {"overall": 2}}, coverage={"main": {"frames/missing": 2}})
    with pytest.raises(ValueError):
        build.require_evidence(meta)
    meta["coverage"]["main"] = {"frames/ok": 2, "transcript/partial": 2}
    build.require_evidence(meta)
