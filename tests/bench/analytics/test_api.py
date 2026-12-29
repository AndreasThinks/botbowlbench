from flask import Flask
from bench.analytics import api, store


def test_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYTICS_DIR", str(tmp_path))
    app = Flask(__name__)
    api.install(app)
    client = app.test_client()
    base = "/api/analytics/v1/"
    assert client.get(base + "rankings").status_code == 503
    db = store.open_stage(tmp_path, False)
    store.put(db, "main", "overall", "rankings", "", {"models": []})
    store.finish(
        db,
        dict(
            id="a" * 64,
            cutoff="2026-01-01",
            versions={},
            protocol="1.7",
            counts={"main": {"overall": 0}},
        ),
    )
    db.close()
    store.publish(tmp_path)
    assert client.get(base + "rankings").json["data"]["models"] == []
    assert client.get(base + "manifest").json["snapshot"] == "a" * 64
    assert client.get(base + "manifest?snapshot=" + "b" * 64).status_code == 409
    assert client.get(base + "manifest?pool=kaggle&view=provider_clean").status_code == 400
    assert client.get(base + "export/evidence.jsonl").status_code == 404
    assert client.post(base + "rankings").status_code == 405
    (tmp_path / "status.json").write_text('{"stale":true,"secret":"not public"}')
    response = client.get(base + "rankings")
    assert response.json["stale"] and b"not public" not in response.data
    assert client.get(base + "export/models.jsonl").data == b""
    assert client.get(base + "compare?a=a&b=a").status_code == 400
