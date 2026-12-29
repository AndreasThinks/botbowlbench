"""Isolated Flask fixture server for analytics browser tests (never starts the scheduler)."""
import os
import tempfile
from pathlib import Path

_temp = tempfile.TemporaryDirectory(prefix="botbowl-analytics-browser-", dir=os.environ.get("TMPDIR"))
root = _temp.name
os.environ["DATA_DIR"] = str(Path(root) / "bench-data")
os.environ["ANALYTICS_DIR"] = str(Path(root) / "analytics")
Path(os.environ["ANALYTICS_DIR"]).mkdir(parents=True, exist_ok=True)
Path(os.environ["ANALYTICS_DIR"], "CURRENT").write_text("fixture", encoding="utf-8")

from bench.web import create_app  # noqa: E402
from flask import render_template  # noqa: E402

app = create_app(start_scheduler=False)

@app.get("/fixture/no-analytics")
def no_analytics():
    return render_template("leaderboard.html", page="leaderboard", analytics_enabled=False)

@app.get("/fixture/model/<model_id>")
def model_fixture(model_id):
    return render_template("model.html", page="leaderboard", model_id=model_id, analytics_enabled=True)

@app.get("/fixture/replay/<match_id>")
def replay_fixture(match_id):
    return render_template("match.html", page="match", match_id=match_id, api_base=f"/api/matches/{match_id}", kaggle=False, community=None, analytics_enabled=True)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8766")), threaded=True, use_reloader=False)
