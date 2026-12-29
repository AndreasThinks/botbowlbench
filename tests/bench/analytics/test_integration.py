from bench.web import create_app


def test_transcript_contract(tmp_path):
    from bench.analytics import build, source, contracts, dictionary

    game = dict(id="g", pool="main", home_model="a", away_model="b", home_stats={"tool_calls": 1})
    log = source.paths(tmp_path, game)[1]
    log.parent.mkdir(exist_ok=True)
    log.write_bytes(b'{"type":"result"}\n')
    result = build.analyse_one(tmp_path, game, dict(hashes=source.evidence(tmp_path, game)[3]))
    totals, units = contracts.totals([game], {"g": result})
    assert "tool_choice_condition" not in units and "executed" in units
    assert result["tool_choice_condition"]["home"] == "unknown"
    assert result["tool_reconciliation"]["home"]["status"] == "partial"
    assert dictionary.dictionary(units)


def test_isolation(bench_env, monkeypatch, tmp_path):
    monkeypatch.delenv("ANALYTICS_DIR", raising=False)
    route = "/api/analytics/v1/manifest"
    assert create_app(False).test_client().get(route).status_code == 404
    monkeypatch.setenv("ANALYTICS_DIR", str(tmp_path / "derived"))
    client = create_app(False).test_client()
    assert client.get(route).status_code == 503
    assert client.get("/api/status").status_code == 200
    assert client.get("/leaderboard").status_code == 200
