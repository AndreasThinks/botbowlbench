import json
import subprocess
import sys
from bench import version


def test_without_assets(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    (root / "matches.jsonl").write_text(
        json.dumps(
            dict(
                id="x",
                status="completed",
                home_score=0,
                away_score=0,
                meta={"harness": {"protocol_version": version.PROTOCOL_VERSION}},
            )
        )
    )
    out = tmp_path / "out"
    p = subprocess.run(
        [sys.executable, "-m", "bench.analytics", "audit", "--source", str(root), "--out", str(out)]
    )
    assert p.returncode == 0
    row = json.loads((out / "coverage.jsonl").read_text())
    assert row["eligible"] and row["frames"] == row["transcript"] == "missing"
