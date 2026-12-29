import json
from flask import Flask
from bench.analytics import api, store


def test_export_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYTICS_DIR", str(tmp_path))
    app = Flask(__name__)
    api.install(app)
    client = app.test_client()
    db = store.open_stage(tmp_path, False)
    model = {"id": "m", "played": 1, "elo": 1500}
    metric = dict(value=0.5, num=1, den=2, unit="rate", status="ok")

    def put(*args):
        store.put(db, "main", "overall", *args)

    put("rankings", "", dict(models=[model], dictionary={"rate": {"label": "Rate"}}))
    put("models", "m", dict(model, metrics={"rate": metric}))
    put(
        "matches",
        "one",
        dict(manifest={"id": "one"}, home={"rate": metric}, away={}, drives=[{"start": 4}], issues=[]),
    )
    store.finish(
        db,
        dict(
            id="a" * 64,
            cutoff="2026-01-01",
            versions={},
            protocol="1.7",
            counts={"main": {"overall": 1}},
            coverage={"main": {"frames/ok": 1}},
        ),
    )
    db.close()
    store.publish(tmp_path)
    url = "/api/analytics/v1/"
    profile = client.get(url + "models/m").json
    assert profile["coverage"] == {"frames/ok": 1}
    for kind in ["manifest", "metrics", "models", "dictionary", "drives"]:
        response = client.get(url + "export/" + kind + ".jsonl?snapshot=" + profile["snapshot"])
        assert response.status_code == 200 and response.is_streamed
        line = json.loads(response.data)
        assert line["snapshot"] == profile["snapshot"] and line["view"] == "overall"
        if kind == "models":
            assert line["data"]["metrics"] == profile["data"]["metrics"]
        if kind == "metrics":
            assert line["data"]["num"] == 1 and line["data"]["side"] == "home"
