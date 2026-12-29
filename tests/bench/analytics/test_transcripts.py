from bench.analytics.transcripts import analyse
from bench.analytics.tools import compact_record


def test_compaction_drops_large_prompt_and_message_payloads():
    payload = "x" * 100_000
    compact = compact_record(
        {
            "type": "llm_call",
            "side": "home",
            "prompt": payload,
            "response": {"message": {"content": payload, "tool_calls": []}},
        }
    )
    assert payload not in repr(compact)
    assert "prompt" not in compact and "response" not in compact


def test_call_tool_join_and_recovery_rates():
    match = {"id": "m", "home_stats": {"tool_calls": 3, "invalid_tool_calls": 1}}
    records = [
        {
            "type": "llm_call",
            "side": "home",
            "episode": "e",
            "response": {
                "message": {
                    "tool_calls": [
                        {"id": "a", "function": {"name": "move", "arguments": "{}"}},
                        {"id": "b", "function": {"name": "move", "arguments": "{}"}},
                    ]
                }
            },
        },
        {"type": "tool", "side": "away", "episode": "x", "call_id": "a", "ok": True},
        {"type": "tool", "side": "home", "episode": "e", "call_id": "a", "ok": False},
        {
            "type": "llm_call",
            "side": "home",
            "episode": "e",
            "response": {
                "message": {
                    "tool_calls": [
                        {"id": "c", "function": {"name": "move", "arguments": "{}"}},
                    ]
                }
            },
        },
        {"type": "tool", "side": "home", "episode": "e", "call_id": "c", "ok": True},
        {
            "type": "action",
            "side": "home",
            "episode": "e",
            "half": 1,
            "turn": 1,
            "activation": "p1",
            "success_probability": 0.9,
        },
        {
            "type": "action_outcome",
            "side": "home",
            "half": 1,
            "turn": 1,
            "activation": "p1",
            "ok": False,
        },
    ]
    out = analyse(records, match)
    assert out["home"]["valid_tool_rate"]["num"] == 1
    assert out["home"]["valid_tool_rate"]["den"] == 2
    assert out["home"]["clean_reply_rate"]["value"] == 1
    assert all(
        v["value"] is None or 0 <= v["value"] <= 1
        for v in out["home"].values()
        if isinstance(v, dict) and "value" in v
    )
    assert out["joins"]["action_outcome_rate"]["num"] == 0
    reconciliation = out["joins"]["tool_count_reconciliation"]["home"]
    assert reconciliation["difference"] == 1
    assert reconciliation["status"] == "partial"
    assert reconciliation["reason"] == "unmatched_tool_calls"


def test_empty_evidence_is_missing_not_zero_score():
    out = analyse([], {"id": "empty"})
    assert out["home"]
    assert out["home"]["valid_tool_rate"]["value"] is None
    assert out["away"]["valid_tool_rate"]["value"] is None


def test_engine_turnover_event_is_joined_but_not_mislabeled_as_action_success():
    records = [
        {
            "type": "action",
            "side": "home",
            "half": 2,
            "turn": 7,
            "activation": 3,
            "action": "START_MOVE",
        },
        {
            "type": "action",
            "side": "home",
            "half": 2,
            "turn": 7,
            "activation": 3,
            "action": "move",
            "success_est": 0.85,
        },
        {
            "type": "action",
            "side": "home",
            "half": 2,
            "turn": 7,
            "activation": 3,
            "action": "block",
            "success_est": 0.72,
        },
        {
            "type": "action_outcome",
            "side": "home",
            "half": 2,
            "turn": 7,
            "activation": 3,
            "turnover": True,
            "touchdown": False,
        },
    ]
    out = analyse(records, {"id": "m"})
    assert out["joins"]["action_outcomes"][0]["action_type"] == "block"
    assert out["joins"]["action_outcomes"][0]["engine_outcome"]["turnover"] is True
    assert out["joins"]["action_outcome_rate"]["value"] is None
    assert out["joins"]["action_starts"]["value"] == 1
    assert out["joins"]["attempted_primitives"]["value"] == 2


def test_pre_execution_false_is_not_a_resolved_outcome():
    records = [
        {"type": "action", "side": "home", "half": 1, "turn": 2, "activation": 1, "success_est": 0.7},
        {
            "type": "action_outcome",
            "side": "home",
            "half": 1,
            "turn": 2,
            "activation": 1,
            "ok": False,
            "pre_execution": True,
        },
    ]
    out = analyse(records, {})
    assert out["joins"]["action_outcome_rate"]["value"] is None


def test_risk_is_integrated_per_side_with_metric_denominators_definitions_and_effective_choice():
    records = [
        {
            "type": "meta",
            "settings": {"tool_choice": "required"},
            "models": {
                "home": {"health": {"tool_choice": {"requested": "required", "effective": "auto"}}},
                "away": {"health": {"tool_choice": {"requested": "required", "effective": "required"}}},
            },
        },
        {"type": "action", "side": "home", "half": 1, "turn": 1, "activation": 1, "success_est": 0.9},
        {"type": "action", "side": "home", "half": 1, "turn": 1, "activation": 2, "success_est": 0.5},
        {"type": "action", "side": "away", "half": 1, "turn": 1, "activation": 1, "success_est": 0.4},
    ]
    out = analyse(records, {"home_stats": {"safe_first_rate": 0.75, "turnovers": 2}})
    home = out["home"]
    assert home["risk_order_v2"]["num"] == 1 and home["risk_order_v2"]["den"] == 1
    assert home["risk_informative_pairs"]["num"] == 1
    assert home["risk_ties"]["num"] == 0
    assert home["risk_contributing_turns"]["num"] == 1
    assert home["cross_activation_sensitivity"]["den"] == 1
    assert home["turnover_cost"]["num"] == 2 and home["turnover_cost"]["den"] == 1
    assert home["safe_first_rate"]["value"] == 0.75
    assert home["tool_choice_condition"] == "auto"
    assert out["away"]["tool_choice_condition"] == "required"
    assert set(home) - {"tool_choice_condition"} <= set(out["definitions"])
    assert {
        "action_outcome_rate",
        "engine_outcome_events",
        "turnover_outcomes",
        "touchdown_outcomes",
        "action_starts",
        "attempted_primitives",
        "resolved_outcomes",
        "unknown_outcomes",
        "ambiguous_outcomes",
        "unmatched_calls",
        "unmatched_tool_results",
        "harness_errors",
        "tool_count_reconciliation",
    } <= set(out["definitions"])
    assert out["luck_evidence"]["score"] is None
    assert out["luck_evidence"]["realized_roll_observations"] == 0


def test_missing_side_effective_tool_choice_is_unknown_not_global_fallback():
    out = analyse(
        [
            {
                "type": "meta",
                "settings": {"tool_choice": "required"},
                "models": {"home": {"health": {"tool_choice": {"requested": "required"}}}},
            }
        ],
        {},
    )
    assert out["home"]["tool_choice_condition"] == "unknown"
    assert out["away"]["tool_choice_condition"] == "required"


def test_duplicate_call_ids_are_fifo_and_unmatched_join_is_indexed():
    records = [
        {
            "type": "llm_call",
            "side": "home",
            "episode": "e",
            "response": {
                "message": {
                    "tool_calls": [
                        {"id": "dup", "function": {"name": "move", "arguments": '{"x":1}'}},
                        {"id": "dup", "function": {"name": "move", "arguments": '{"x":2}'}},
                    ]
                }
            },
        },
        {"type": "tool", "side": "home", "episode": "e", "call_id": "dup", "ok": False},
    ]
    out = analyse(records, {})
    assert out["counts"]["home"]["executed"]["value"] == 1
    assert out["joins"]["unmatched_calls"]["home"]["unmatched_calls"]["value"] == 1
