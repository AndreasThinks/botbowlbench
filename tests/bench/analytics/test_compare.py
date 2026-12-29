from bench.analytics.compare import compare


def test_common_opponent_mean_is_equal_opponent_weighted():
    ms = []
    for model, winner in [("a", "home"), ("a", "home"), ("b", "away"), ("b", "away")]:
        ms.append({"home_model": model, "away_model": "x", "winner": winner, "id": str(len(ms))})
    c = compare(ms, "a", "b")
    assert c["common"] == [{"id": "x", "a_games": 2, "b_games": 2, "a_score": 2.0, "b_score": 0.0}]
    assert c["contrast"] == 1
    assert c["common"][0]["a_games"] == 2 and c["common"][0]["b_games"] == 2


def test_direct_reversal_is_from_a_perspective():
    m = {"home_model": "b", "away_model": "a", "winner": "home"}
    assert compare([m], "a", "b")["wdl"]["losses"] == 1


def test_both_orientations_return_whitelisted_direct_and_common_rows():
    matches = [
        {
            "id": "ab1",
            "home_model": "a",
            "away_model": "b",
            "winner": "home",
            "home_score": 2,
            "away_score": 1,
            "finished_at": "2026-01-01",
            "extra": "secret",
        },
        {
            "id": "ax",
            "home_model": "a",
            "away_model": "x",
            "winner": "home",
            "home_score": 1,
            "away_score": 0,
            "finished_at": "2026-01-02",
        },
        {
            "id": "bx",
            "home_model": "b",
            "away_model": "x",
            "winner": "away",
            "home_score": 0,
            "away_score": 1,
            "finished_at": "2026-01-03",
        },
    ]
    left = compare(matches, "a", "b", probability=0.8)
    right = compare(matches, "b", "a", probability=0.2)
    assert left["probability"] == 0.8 and right["probability"] == 0.2
    assert left["direct"] == [
        {
            "id": "ab1",
            "home_model": "a",
            "away_model": "b",
            "home_score": 2,
            "away_score": 1,
            "finished_at": "2026-01-01",
        }
    ]
    assert right["direct"] == left["direct"]
    assert left["common"] == [{"id": "x", "a_games": 1, "b_games": 1, "a_score": 1.0, "b_score": 0.0}]
    assert right["common"][0]["a_games"] == 1 and right["common"][0]["a_score"] == 0.0
    assert left["contrast"] == 1 and right["contrast"] == -1
    assert left["side_split"] == {"a_home": 1, "a_away": 0}
    assert left["wdl"] == {"wins": 1, "draws": 0, "losses": 0}
