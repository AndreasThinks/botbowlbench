from bench.analytics.frames import decode_frame


def test_decode_resolves_carrier_even_when_ball_also_on_ground():
    teams = {
        "home": {
            "team_id": "H",
            "state": {"score": 0, "turn": 1},
            "players_by_id": {"p": {"player_id": "p", "team_id": "H", "position": {"x": 3, "y": 2}}},
        },
        "away": {"team_id": "A", "state": {"score": 0, "turn": 1}, "players_by_id": {}},
    }
    raw = {
        "state": {
            "half": 1,
            "round": 1,
            "current_team_id": "A",
            "home_team": teams["home"],
            "away_team": teams["away"],
            "pitch": {
                "board": [[None] * 18 for _ in range(11)],
                "balls": [{"position": {"x": 3, "y": 2}, "on_ground": True, "is_carried": True}],
            },
        }
    }
    got = decode_frame(raw, 7)
    assert got["index"] == 7
    assert got["active_team"] == "away"
    assert got["carrier"] == {"side": "home", "player_id": "p", "x": 3, "y": 2}
    assert got["progress"]["home"] == 13 / 15
    assert got["pitch_bounds"] == {"min_x": 1, "max_x": 16, "min_y": 1, "max_y": 9}


def test_missing_team_ids_do_not_invent_home_receiver_or_actor():
    raw = {
        "state": {
            "half": 1,
            "current_team_id": None,
            "home_team": {"state": {}, "players_by_id": {}},
            "away_team": {"state": {}, "players_by_id": {}},
            "pitch": {"board": [], "balls": []},
        }
    }
    frame = decode_frame(raw)
    assert frame["receiver"] is None
    assert frame["active_team"] is None


def test_carried_ball_without_resolvable_player_is_unknown_not_loose():
    raw = {
        "state": {
            "half": 1,
            "home_team": {"team_id": "H", "state": {}, "players_by_id": {}},
            "away_team": {"team_id": "A", "state": {}, "players_by_id": {}},
            "pitch": {
                "board": [[None] * 18 for _ in range(11)],
                "balls": [{"position": {"x": 4, "y": 4}, "on_ground": True, "is_carried": True}],
            },
        }
    }
    frame = decode_frame(raw)
    assert frame["carrier"] is None
    assert frame["carrier_ambiguous"] is True
    assert frame["loose_ball"] is False


def test_progress_uses_goal_zone_semantics_and_alternative_dimensions():
    teams = {
        "home": {
            "team_id": "H",
            "state": {"score": 0, "turn": 1},
            "players_by_id": {"h": {"player_id": "h", "team_id": "H", "position": {"x": 3, "y": 2}}},
        },
        "away": {
            "team_id": "A",
            "state": {"score": 0, "turn": 1},
            "players_by_id": {"a": {"player_id": "a", "team_id": "A", "position": {"x": 14, "y": 3}}},
        },
    }
    raw = {
        "state": {
            "half": 2,
            "round": 1,
            "home_team": teams["home"],
            "away_team": teams["away"],
            "pitch": {
                "board": [[None] * 22 for _ in range(15)],
                "balls": [{"position": {"x": 3, "y": 2}, "is_carried": True, "on_ground": False}],
            },
        }
    }
    result = decode_frame(raw)
    assert result["progress"]["home"] == 17 / 19
    assert result["pitch_bounds"] == {"min_x": 1, "max_x": 20, "min_y": 1, "max_y": 13}
    # Reversing the arena's end-zone tags reverses home attack direction too.
    board = [[None] * 22 for _ in range(15)]
    for row in board:
        row[1], row[20] = "HOME_TOUCHDOWN", "AWAY_TOUCHDOWN"
    raw["state"]["pitch"]["board"] = board
    assert decode_frame(raw)["progress"]["home"] == 2 / 19
    assert decode_frame(raw)["team_direction"]["home"] == "right"
