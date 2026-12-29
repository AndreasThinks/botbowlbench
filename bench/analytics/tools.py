"""Tool-call joins and recovery metrics with compact, source-ordered evidence."""

from collections import defaultdict, deque
from bisect import bisect_right
import json
import re


_PASSIVE = {"get_state", "get_legal_actions", "get_player", "send_message", "reflect", "update_notes"}


def _calls(record):
    return ((record.get("response") or {}).get("message") or {}).get("tool_calls") or []


def _error_class(record):
    text = str(
        record.get("error_class") or record.get("error") or record.get("result") or "unknown"
    ).lower()
    return re.sub(r"[^a-z#]+", "_", re.sub(r"\b\d+\b", "#", text)).strip("_")[:80] or "unknown"


def compact_record(record):
    """Drop prompt/content/tool-result payloads; retain only fields used by evidence joins."""
    kind = record.get("type")
    base = {"type": kind, "side": record.get("side"), "episode": record.get("episode")}
    if kind == "llm_call":
        source_calls = record.get("calls") if "calls" in record else _calls(record)
        calls = []
        for call in source_calls or []:
            fn = call.get("function") or {}
            calls.append(
                {
                    "id": call.get("id"),
                    "function": {
                        "name": fn.get("name", call.get("name", "unknown")),
                        "arguments": fn.get("arguments", call.get("arguments", {})),
                    },
                }
            )
        response = record.get("response") or {}
        return {
            **base,
            "turn": record.get("turn"),
            "calls": calls,
            "finish_reason": response.get("finish_reason", record.get("finish_reason")),
            "transport_error": bool(record.get("transport_error")),
            "harness_substitution": bool(record.get("harness_substitution")),
        }
    if kind == "tool":
        return {
            **base,
            "call_id": record.get("call_id", record.get("tool_call_id")),
            "ok": record.get("ok"),
            "has_ok": record.get("has_ok", "ok" in record),
            "intervention": bool(
                record.get("fallback")
                or record.get("forced_intervention")
                or record.get("harness_substitution")
                or record.get("intervention")
                or record.get("source") in ("fallback", "harness")
            ),
            "error_class": _error_class(record),
        }
    if kind == "action":
        keep = (
            "half",
            "turn",
            "activation",
            "player",
            "player_id",
            "action",
            "action_type",
            "success_probability",
            "success_est",
            "probability",
            "score_diff",
            "score_difference",
            "score_delta",
            "remaining_turns",
            "turns_remaining",
            "turnover",
            "turnover_censored",
        )
        return {**base, **{k: record[k] for k in keep if k in record}}
    if kind == "action_outcome":
        keep = (
            "half",
            "turn",
            "activation",
            "player_id",
            "ok",
            "success",
            "pre_execution",
            "phase",
            "turnover",
            "touchdown",
            "roll",
            "rolls",
            "dice",
            "dice_result",
            "actual_success",
        )
        return {**base, **{k: record[k] for k in keep if k in record}}
    if kind == "meta":
        settings = record.get("settings") or {}
        models_src = record.get("models") or {}
        models = {}
        for side in ("home", "away"):
            health = (models_src.get(side) or {}).get("health") or {}
            models[side] = (
                {"health": {"tool_choice": health["tool_choice"]}} if "tool_choice" in health else {}
            )
        return {"type": kind, "settings": {"tool_choice": settings.get("tool_choice")}, "models": models}
    if kind in {"llm_error", "harness_error", "result"}:
        return base
    return base


def _metric(num, den):
    return {
        "num": num,
        "den": den,
        "value": num / den if den else None,
        "status": "ok" if den else "missing",
        "unit": "rate",
        "reason": None if den else "no_resolved_evidence",
    }


def _arg_key(call):
    fn = call.get("function") or {}
    args = fn.get("arguments", {})
    try:
        if isinstance(args, str):
            args = json.loads(args)
    except (TypeError, ValueError):
        pass
    return fn.get("name", "unknown"), json.dumps(
        args, sort_keys=True, separators=(",", ":"), default=str
    )


def _actionable(call):
    return (call.get("function") or {}).get("name", "unknown") not in _PASSIVE


def _count_metric(value):
    return {"num": value, "den": 1, "value": value, "status": "ok", "unit": "count", "reason": None}


def analyse(records, match):
    """Calculate per-side tool quality; ``ok`` is the only engine acceptance signal."""
    compact = [compact_record(r) for r in records]
    replies = {s: [] for s in ("home", "away")}
    # FIFO preserves source order if a provider reuses a call ID.
    pending = defaultdict(deque)
    joined = {s: [] for s in replies}
    unmatched_results = 0
    for index, record in enumerate(compact):
        side, episode = record.get("side"), record.get("episode")
        if record["type"] == "llm_call" and side in replies:
            entry = {
                "index": index,
                "episode": episode,
                "turn": record.get("turn"),
                "calls": record["calls"],
                "finish_reason": record.get("finish_reason"),
                "transport_error": record["transport_error"],
                "harness_substitution": record["harness_substitution"],
                "results": [None] * len(record["calls"]),
            }
            replies[side].append(entry)
            for pos, call in enumerate(entry["calls"]):
                if isinstance(call.get("id"), str) and call["id"].strip():
                    pending[(side, episode, call["id"])].append((entry, pos, call))
        elif record["type"] == "tool" and side in replies and record.get("has_ok"):
            if not isinstance(record.get("call_id"), str) or not isinstance(record.get("ok"), bool):
                unmatched_results += 1
                continue
            queue = pending.get((side, episode, record.get("call_id")))
            if not queue:
                unmatched_results += 1
                continue
            entry, pos, call = queue.popleft()
            result = {
                "index": index,
                "ok": record["ok"],
                "intervention": record["intervention"],
                "error_class": record["error_class"],
                "call": call,
                "entry": entry,
            }
            entry["results"][pos] = result
            joined[side].append(result)
    result, audit = {}, {}
    complete = any(r["type"] == "result" for r in compact)
    for side in replies:
        side_tools = joined[side]
        model_tools = [
            x
            for x in side_tools
            if not x["intervention"] and not str(x["entry"].get("episode") or "").endswith("#reflect")
        ]
        accepted = sum(x["ok"] for x in model_tools)
        clean = clean_den = no_tool = length = unresolved = transport = harness = reflections = tails = 0
        for entry in replies[side]:
            if str(entry["episode"] or "").endswith("#reflect"):
                reflections += 1
                continue
            if entry["transport_error"]:
                transport += 1
                continue
            if entry["harness_substitution"]:
                harness += 1
                continue
            if entry["finish_reason"] == "length":
                length += 1
            rs = entry["results"]
            if any(x is None for x in rs):
                unresolved += 1
                if any(x is not None for x in rs):
                    tails += sum(x is None for x in rs)
                continue
            clean_den += 1
            if not entry["calls"]:
                no_tool += 1
            if entry["calls"] and all(x["ok"] and not x["intervention"] for x in rs):
                clean += 1
        attempts = []
        for entry in replies[side]:
            if str(entry["episode"] or "").endswith("#reflect"):
                continue
            for pos, call in enumerate(entry["calls"]):
                res = entry["results"][pos]
                if res is not None and _actionable(call):
                    attempts.append({"entry": entry, "call": call, "result": res, "pos": pos})
        episodes, active, previous = [], [], None
        for attempt in attempts:
            entry, res = attempt["entry"], attempt["result"]
            key = (entry["episode"], entry["turn"])
            if res["intervention"] or res["ok"] or key != previous:
                if active:
                    episodes.append(active)
                    active = []
            if not res["intervention"] and not res["ok"]:
                active.append(attempt)
            previous = key if not res["intervention"] and not res["ok"] else None
        if active:
            episodes.append(active)
        attempt_groups = defaultdict(list)
        for attempt in attempts:
            entry = attempt["entry"]
            attempt_groups[(entry["episode"], entry["turn"])].append(attempt)
        attempt_indices = {
            key: [a["entry"]["index"] for a in group] for key, group in attempt_groups.items()
        }
        recovery_num = recovery_den = repeated_num = repeated_den = unresolved_num = unresolved_den = 0
        for rejection_run in episodes:
            first = rejection_run[0]
            entry, call, bad = first["entry"], first["call"], first["result"]
            key = (entry["episode"], entry["turn"])
            group = attempt_groups[key]
            indices = attempt_indices[key]
            pos = bisect_right(indices, bad["index"])
            nxt = group[pos] if pos < len(group) else None
            if nxt is None:
                if complete:
                    unresolved_num += 1
                    unresolved_den += 1
                continue
            if nxt["result"]["intervention"]:
                continue
            if complete:
                unresolved_den += 1
            recovery_den += 1
            if nxt["result"]["ok"]:
                recovery_num += 1
            else:
                repeated_den += 1
                if (
                    _arg_key(nxt["call"]) == _arg_key(call)
                    and nxt["result"]["error_class"] == bad["error_class"]
                ):
                    repeated_num += 1
        result[side] = {
            "valid_tool_rate": _metric(accepted, len(model_tools)),
            "clean_reply_rate": _metric(clean, clean_den),
            "immediate_recovery": _metric(recovery_num, recovery_den),
            "repeated_error": _metric(repeated_num, repeated_den),
            "unresolved_at_turn_end": _metric(unresolved_num, unresolved_den),
            "counts": {
                "executed": _count_metric(len(model_tools)),
                "accepted": _count_metric(accepted),
                "interventions": _count_metric(sum(x["intervention"] for x in side_tools)),
                "reflection_only_tools": _count_metric(
                    sum(str(x["entry"].get("episode") or "").endswith("#reflect") for x in side_tools)
                ),
                "completed_gameplay_replies": _count_metric(clean_den),
                "no_tool_replies": _count_metric(no_tool),
                "length_cut_replies": _count_metric(length),
                "unresolved_batches": _count_metric(unresolved),
                "unexecuted_batch_tail_calls": _count_metric(tails),
                "transport_errors": _count_metric(
                    transport + sum(r["type"] == "llm_error" and r.get("side") == side for r in compact)
                ),
                "harness_substitutions": _count_metric(
                    harness
                    + sum(r["type"] == "harness_error" and r.get("side") == side for r in compact)
                ),
                "reflection_only_replies": _count_metric(reflections),
                "rejection_episodes": _count_metric(len(episodes)),
            },
        }
        unmatched_call_count = sum(
            e["results"].count(None)
            for e in replies[side]
            if not str(e["episode"] or "").endswith("#reflect")
        )
        unmatched_reflection_call_count = sum(
            e["results"].count(None)
            for e in replies[side]
            if str(e["episode"] or "").endswith("#reflect")
        )
        audit[side] = {
            "llm_tool_calls": sum(len(e["calls"]) for e in replies[side]),
            "joined_tool_results": len(side_tools),
            "gameplay_results": sum(
                not str(x["entry"].get("episode") or "").endswith("#reflect") for x in side_tools
            ),
            "reflection_results": sum(
                str(x["entry"].get("episode") or "").endswith("#reflect") for x in side_tools
            ),
            "unmatched_calls": unmatched_call_count,
            "unmatched_reflection_calls": unmatched_reflection_call_count,
            "reflection_only_call_events": sum(
                len(e["calls"]) for e in replies[side] if str(e["episode"] or "").endswith("#reflect")
            ),
        }
    audit["unmatched_tool_results"] = unmatched_results
    metadata = next((r for r in compact if r["type"] == "meta"), {})
    settings = (
        metadata.get("settings")
        or (match.get("meta") or {}).get("settings")
        or match.get("settings")
        or {}
    )
    models = metadata.get("models") or ((match.get("meta") or {}).get("models") or {})
    tool_choice = {}
    for side in ("home", "away"):
        health = (models.get(side) or {}).get("health") or {}
        if "tool_choice" in health:
            effective = health.get("tool_choice")
            if isinstance(effective, dict):
                effective = effective.get("effective")
            tool_choice[side] = effective if effective is not None else "unknown"
        else:
            tool_choice[side] = settings.get("tool_choice", "unknown")
        if tool_choice[side] not in ("auto", "required", "none"):
            tool_choice[side] = "unknown"
    issues = (
        []
        if any(result[s]["counts"]["executed"]["value"] for s in result)
        else ["no_joined_tool_results"]
    )
    if unmatched_results:
        issues.append("unmatched_tool_results")
    return {
        "home": result["home"],
        "away": result["away"],
        "issues": issues,
        "tool_choice_condition": tool_choice,
        "join_audit": audit,
    }
