from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "bench/static"


def test_workshop_board():
    board = (STATIC / "board.js").read_text()
    assert "/static/img" not in board
    assert "/bench-static/workshop" in board
    for kit in ("home", "away"):
        for chassis in ("boiler", "launcher", "ram", "cricket"):
            for pose in ("lineup", "active", "fallen"):
                path = STATIC / f"workshop/{pose}/{chassis}-{kit}.png"
                assert path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    for weather in ("nice", "rain", "sunny", "heat", "blizzard"):
        assert (STATIC / f"workshop/{weather}.svg").is_file()
        assert (STATIC / f"workshop/{weather}.webp").is_file()


def test_reports_without_viewer(monkeypatch):
    import hashlib
    import json
    from bench import render
    # Freeze the exact table used before removing the legacy Angular viewer.
    monkeypatch.setattr(render, "__file__", "/unused/render.py")
    data = json.dumps(render._load_log_texts(), sort_keys=True).encode()
    assert hashlib.sha256(data).hexdigest() == "ac95442f1e95aec40c8c3a04186361a688c1b3ecae5ce9e3b49ec03bd4bf41ee"


def test_only_bench_assets(bench_env):
    from bench.web import create_app
    client = create_app(start_scheduler=False).test_client()
    assert client.get("/board").status_code == 404
    assert client.get("/static/js/services.js").status_code == 404
    assert client.get("/bench-static/workshop/nice.webp").status_code == 200
