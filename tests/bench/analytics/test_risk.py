from bench.analytics.risk import analyse, order_counts


def test_order_counts_keeps_equal_estimates_out_of_concordant_pairs():
    assert order_counts([1.0, 1.0, 0.5]) == (2, 0, 1)
    assert order_counts([0.5, 1.0]) == (0, 1, 0)
    assert order_counts([1.0, 1.0]) == (0, 0, 1)


def test_risk_order_is_within_team_turn_and_reports_dependencies_not_luck():
    records = [
        {
            "type": "action",
            "side": "home",
            "half": 1,
            "turn": 2,
            "activation": "p1",
            "success_probability": 0.9,
        },
        {
            "type": "action",
            "side": "home",
            "half": 1,
            "turn": 2,
            "activation": "p1",
            "success_probability": 0.4,
        },
        {
            "type": "action",
            "side": "home",
            "half": 1,
            "turn": 3,
            "activation": "p2",
            "success_probability": 0.1,
        },
        {
            "type": "action",
            "side": "away",
            "half": 1,
            "turn": 2,
            "activation": "p3",
            "success_probability": 0.2,
        },
    ]
    out = analyse(records, {"home_stats": {"safe_first_rate": 0.8, "avg_risky_success": 0.7}})
    assert (out["concordant"], out["discordant"], out["ties"]) == (1, 0, 0)
    assert out["informative_pairs"] == 1
    assert out["safe_first_rate"]["home"] == 0.8
    assert out["luck_evidence"]["outcome_joined"] is False
    assert out["luck_evidence"]["score"] is None
    assert out["luck_evidence"]["expected_success_estimates"] == 4
    assert "same_activation_dependency" in out["issues"]


def test_final_turn_desperation_is_separated_only_with_known_context():
    records = [
        {
            "type": "action",
            "side": "home",
            "half": 2,
            "turn": 8,
            "activation": 1,
            "success_est": 0.9,
            "score_diff": -1,
            "remaining_turns": 1,
        },
        {
            "type": "action",
            "side": "home",
            "half": 2,
            "turn": 8,
            "activation": 2,
            "success_est": 0.5,
            "score_diff": -1,
            "remaining_turns": 1,
        },
        {"type": "action", "side": "away", "half": 2, "turn": 8, "activation": 3, "success_est": 0.7},
    ]
    out = analyse(records, {})
    assert out["final_turn_desperation"]["rate"]["value"] == 1
    assert out["normal_play"]["rate"]["value"] is None
    assert out["context_unknown_actions"] == 1


def test_no_informative_pair_has_no_risk_score():
    out = analyse([], {})
    assert out["informative_pairs"] == 0
    assert out["risk_order_v2"]["value"] is None
    assert out["safe_first_rate"] == {"home": None, "away": None}
