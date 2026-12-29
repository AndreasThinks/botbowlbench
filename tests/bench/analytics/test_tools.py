from bench.analytics.tools import analyse


def test_passive_observation_does_not_end_episode_and_reflection_is_separate():
    records = [
        {
            "type": "llm_call",
            "side": "home",
            "episode": "turn",
            "response": {
                "message": {
                    "tool_calls": [
                        {"id": "a", "function": {"name": "move", "arguments": '{"x":1}'}},
                    ]
                }
            },
        },
        {
            "type": "tool",
            "side": "home",
            "episode": "turn",
            "call_id": "a",
            "ok": False,
            "error": "invalid",
        },
        {
            "type": "llm_call",
            "side": "home",
            "episode": "turn",
            "response": {
                "message": {
                    "tool_calls": [
                        {"id": "observe", "function": {"name": "get_state", "arguments": "{}"}},
                    ]
                }
            },
        },
        {"type": "tool", "side": "home", "episode": "turn", "call_id": "observe", "ok": True},
        {
            "type": "llm_call",
            "side": "home",
            "episode": "turn",
            "response": {
                "message": {
                    "tool_calls": [
                        {"id": "b", "function": {"name": "move", "arguments": '{"x":2}'}},
                    ]
                }
            },
        },
        {"type": "tool", "side": "home", "episode": "turn", "call_id": "b", "ok": True},
        {
            "type": "llm_call",
            "side": "home",
            "episode": "turn#reflect",
            "response": {
                "message": {
                    "tool_calls": [
                        {"id": "c", "function": {"name": "reflect", "arguments": "{}"}},
                    ]
                }
            },
        },
        {"type": "tool", "side": "home", "episode": "turn#reflect", "call_id": "c", "ok": True},
    ]
    out_all = analyse(records, {"settings": {"tool_choice": "auto"}})
    assert out_all["tool_choice_condition"]["home"] == "auto"
    out = out_all["home"]
    assert out["immediate_recovery"]["value"] == 1
    assert out["counts"]["reflection_only_replies"]["value"] == 1
    assert out["counts"]["executed"]["value"] == 3


def _call(cid, name="move", args='{"x":1}'):
    return {"id": cid, "function": {"name": name, "arguments": args}}


def test_batch_rejections_are_one_episode_and_not_feedback_recovery():
    records = [
        {
            "type": "llm_call",
            "side": "home",
            "episode": "t",
            "response": {"message": {"tool_calls": [_call("a"), _call("b")]}},
        },
        {"type": "tool", "side": "home", "episode": "t", "call_id": "a", "ok": False, "error": "bad"},
        {"type": "tool", "side": "home", "episode": "t", "call_id": "b", "ok": False, "error": "bad"},
        {"type": "result"},
    ]
    out = analyse(records, {})["home"]
    assert out["counts"]["rejection_episodes"]["value"] == 1
    assert out["immediate_recovery"]["den"] == 0
    assert out["unresolved_at_turn_end"]["value"] == 1


def test_next_attempt_repeats_same_rejected_action_and_error_class():
    records = [
        {
            "type": "llm_call",
            "side": "home",
            "episode": "t",
            "turn": 3,
            "response": {"message": {"tool_calls": [_call("a")]}},
        },
        {
            "type": "tool",
            "side": "home",
            "episode": "t",
            "call_id": "a",
            "ok": False,
            "error": "illegal at 4",
        },
        {
            "type": "llm_call",
            "side": "home",
            "episode": "t",
            "turn": 3,
            "response": {"message": {"tool_calls": [_call("b")]}},
        },
        {
            "type": "tool",
            "side": "home",
            "episode": "t",
            "call_id": "b",
            "ok": False,
            "error": "illegal at 7",
        },
    ]
    out = analyse(records, {})["home"]
    assert out["immediate_recovery"]["value"] == 0
    assert out["repeated_error"]["value"] == 1


def test_truncated_and_unmatched_reply_are_reported_without_clean_credit():
    records = [
        {
            "type": "llm_call",
            "side": "home",
            "episode": "t",
            "finish_reason": "length",
            "response": {"message": {"tool_calls": [_call("a"), _call("b")]}},
        },
        {"type": "tool", "side": "home", "episode": "t", "call_id": "a", "ok": True},
    ]
    out = analyse(records, {})["home"]
    assert out["clean_reply_rate"]["den"] == 0
    assert out["counts"]["length_cut_replies"]["value"] == 1
    assert out["counts"]["unexecuted_batch_tail_calls"]["value"] == 1
