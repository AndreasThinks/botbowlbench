"""Transcript joins, per-side tool/risk metrics and concise metric definitions."""

from bisect import bisect_right

from bench.analytics.risk import analyse as analyse_risk
from bench.analytics.tools import analyse as analyse_tools, compact_record


DEFINITIONS = {
    "valid_tool_rate": (
        'Accepted executed gameplay tools divided by executed gameplay tools with resolved '
        'results; interventions and reflection tools are excluded.'
    ),
    "clean_reply_rate": (
        'Completed gameplay replies with at least one tool and all resolved tools accepted, '
        'divided by completed gameplay replies; no-tool and length-cut replies count in the '
        'denominator, unresolved batches and transport/harness failures do not.'
    ),
    "immediate_recovery": (
        'Rejection episodes whose first subsequent actionable model attempt in the same team turn '
        'is accepted, divided by episodes with an observable next actionable attempt.'
    ),
    "repeated_error": (
        'Observed next actionable attempts that repeat the normalized rejected action and error '
        'class, divided by observed next attempts that are rejected and classifiable.'
    ),
    "unresolved_at_turn_end": (
        'Rejection episodes ending without a new actionable model attempt, divided by rejection '
        'episodes with complete turn evidence.'
    ),
    "risk_order_v2": (
        'Concordant unequal-probability action pairs (earlier action has higher pre-action '
        "success estimate) divided by all unequal-probability pairs within a side's same team "
        'turn; ties are excluded.'
    ),
    "risk_informative_pairs": (
        'Count of within-team-turn action pairs with unequal pre-action success estimates; tied '
        'pairs are excluded.'
    ),
    "risk_ties": (
        'Count of within-team-turn action pairs with equal pre-action success estimates, reported '
        'separately from informative pairs.'
    ),
    "risk_contributing_turns": "Count of side/half/team-turn groups containing at least one unequal-probability pair.",
    "risk_concordant_pairs": (
        'Count of unequal-probability pairs ordered with the higher estimated success probability '
        'first.'
    ),
    "risk_discordant_pairs": (
        'Count of unequal-probability pairs where the lower estimated success probability came '
        'first.'
    ),
    "cross_activation_sensitivity": (
        'Risk ordering rate restricted to pairs from different activation identifiers; this is a '
        'sensitivity view, not an independence claim.'
    ),
    "cross_activation_pairs": "Count of cross-activation comparisons, including ties.",
    "turnover_cost": (
        'Stored side turnover count shown as a companion count; it is not subtracted from or '
        'folded into risk_order_v2.'
    ),
    "safe_first_rate": (
        'Unmodified historical per-side stored safe_first_rate; its source denominator is not '
        'present in the match aggregate.'
    ),
    "final_turn_desperation": (
        'Within-turn risk ordering for actions with a known negative side-relative score '
        'difference and at most one remaining turn; unknown-context actions are excluded.'
    ),
    "normal_play": (
        'Within-turn risk ordering for actions with known score difference and remaining turns '
        'that do not meet the final-turn desperation condition.'
    ),
    "context_unknown_actions": (
        'Count of eligible action estimates lacking known score difference or remaining turns; no '
        'context is imputed.'
    ),
    "action_outcome_rate": (
        'Explicit Boolean action outcomes only; engine turnover/touchdown flags are not treated '
        'as success/failure probabilities.'
    ),
    "engine_outcome_events": "Count of joined action_outcome records carrying turnover or touchdown flags.",
    "turnover_outcomes": "Count of joined engine outcome records whose turnover flag is true.",
    "touchdown_outcomes": "Count of joined engine outcome records whose touchdown flag is true.",
    "action_starts": "Count of recorded actions whose action label starts with START_.",
    "attempted_primitives": "Count of action records with a valid pre-action success estimate.",
    "action_records": "Count of action transcript records, including starts and primitives.",
    "resolved_outcomes": "Count of action_outcome records joined to a preceding eligible action.",
    "unknown_outcomes": "Count of action_outcome records without a resolved unambiguous eligible-action join.",
    "ambiguous_outcomes": "Count of action_outcome records with incomplete join keys.",
    "executed": "Count of resolved executed gameplay tool results, excluding reflection-only calls and interventions.",
    "accepted": "Count of executed gameplay tools accepted by the engine according to top-level ok.",
    "interventions": "Count of resolved tool results explicitly marked as fallback or harness interventions.",
    "reflection_only_tools": "Count of tool results in reflection-only episodes; not gameplay tools.",
    "completed_gameplay_replies": "Count of replies included in the clean-reply denominator.",
    "no_tool_replies": "Count of completed gameplay replies with no tool calls.",
    "length_cut_replies": (
        'Count of gameplay replies whose finish reason is length, including unresolved batches '
        '(reported, but unresolved batches are excluded from the clean-reply denominator).'
    ),
    "unresolved_batches": "Count of gameplay replies with at least one tool call lacking a joined tool result.",
    "unexecuted_batch_tail_calls": "Unmatched tool calls in a reply where another call in that same reply did execute.",
    "transport_errors": "Count of transcript LLM transport-error records or replies explicitly marked transport_error.",
    "harness_substitutions": (
        'Count of replies explicitly marked as harness substitutions or side-scoped harness-error '
        'records.'
    ),
    "reflection_only_replies": "Count of LLM replies in reflection-only episodes; excluded from gameplay reply rates.",
    "rejection_episodes": (
        'Consecutive rejected actionable attempts until acceptance, intervention, or team-turn '
        'boundary; batch calls are one run, not feedback retries.'
    ),
    "reflection_only_call_events": (
        'Count of tool calls issued in reflection-only episodes; excluded from gameplay call '
        'counts.'
    ),
    "unmatched_calls": (
        'Count of model tool calls with no joined tool result at transcript end, excluding '
        'reflection-only calls.'
    ),
    "unmatched_tool_results": "Count of tool results with no preceding matching call by side, episode, and call ID.",
    "harness_errors": "Count of transcript records explicitly marked as harness errors.",
    "tool_count_reconciliation": (
        'Terminal driver tool-call count minus joined gameplay tool results; nonzero differences '
        'remain partial when unmatched calls explain the gap.'
    ),
}


def _metric(num, den, unit="count", status=None, reason=None):
    value = num / den if unit == "rate" and den else (None if unit == "rate" else num)
    return {
        "num": num,
        "den": den,
        "value": value,
        "status": status or ("ok" if den else "missing"),
        "unit": unit,
        "reason": reason if reason is not None else (None if den else "no_resolved_evidence"),
    }


def _action_joins(records):
    actions_by_key = {}
    action_positions = {}
    action_total = action_starts = primitives = 0
    for index, record in enumerate(records):
        if record.get("type") != "action":
            continue
        action_total += 1
        if str(record.get("action", "")).startswith("START_"):
            action_starts += 1
        p = record.get("success_probability", record.get("success_est", record.get("probability")))
        eligible = isinstance(p, (int, float)) and not isinstance(p, bool) and 0 <= p <= 1
        if eligible:
            primitives += 1
        key = (
            record.get("side"),
            record.get("half"),
            record.get("turn"),
            record.get("activation", record.get("player_id")),
        )
        if eligible and all(x is not None for x in key):
            actions_by_key.setdefault(key, []).append((index, record))
    action_positions = {key: [i for i, _ in values] for key, values in actions_by_key.items()}
    previous_available = {key: list(range(len(values))) for key, values in actions_by_key.items()}

    def find_available(key, position):
        if position < 0:
            return -1
        parent = previous_available[key]
        if parent[position] != position:
            parent[position] = find_available(key, parent[position])
        return parent[position]

    joins, ambiguous = [], 0
    for index, outcome in enumerate(records):
        if outcome.get("type") != "action_outcome":
            continue
        key = (
            outcome.get("side"),
            outcome.get("half"),
            outcome.get("turn"),
            outcome.get("activation", outcome.get("player_id")),
        )
        if any(x is None for x in key):
            ambiguous += 1
            joins.append({"status": "unknown", "reason": "incomplete_join_key"})
            continue
        candidates = actions_by_key.get(key, [])
        positions = action_positions.get(key, [])
        cursor = find_available(key, bisect_right(positions, index) - 1) if candidates else -1
        if cursor < 0:
            joins.append({"status": "unknown", "reason": "no_preceding_eligible_action"})
            continue
        action_index, action = candidates[cursor]
        previous_available[key][cursor] = find_available(key, cursor - 1)
        if outcome.get("pre_execution") or outcome.get("phase") in ("before", "pre_execution"):
            joins.append({"status": "unknown", "reason": "pre_execution"})
            continue
        ok = outcome.get("ok", outcome.get("success"))
        engine = {k: outcome[k] for k in ("turnover", "touchdown") if isinstance(outcome.get(k), bool)}
        if not isinstance(ok, bool) and not engine:
            joins.append({"status": "unknown", "reason": "outcome_not_boolean"})
            continue
        joins.append(
            {
                "status": "resolved",
                "ok": ok if isinstance(ok, bool) else None,
                "engine_outcome": engine,
                "action_type": action.get("action", action.get("action_type", action.get("name"))),
            }
        )
    resolved = [x for x in joins if x["status"] == "resolved"]
    known = [x["ok"] for x in resolved if isinstance(x.get("ok"), bool)]
    return joins, action_total, action_starts, primitives, resolved, known, ambiguous


def analyse(records, match):
    """Join compact match transcript evidence and expose metric-ID keyed side maps."""
    compact = [compact_record(r) for r in records]
    tool = analyse_tools(compact, match)
    risk = analyse_risk(compact, match)
    joins, action_total, action_starts, primitives, resolved, known, ambiguous = _action_joins(compact)
    stats = {s: (match.get(s + "_stats") or {}) for s in ("home", "away")}
    by_side = {}
    for side in ("home", "away"):
        metrics = {k: v for k, v in tool[side].items() if k != "counts"}
        metrics.update(risk["by_side"][side])
        metrics["tool_choice_condition"] = tool["tool_choice_condition"][side]
        by_side[side] = metrics
    tool_reconciliation = {}
    for side in ("home", "away"):
        counts = tool["join_audit"][side]
        terminal = stats[side].get("tool_calls")
        difference = terminal - counts["gameplay_results"] if isinstance(terminal, int) else None
        unmatched = counts["unmatched_calls"]
        status = "missing" if difference is None else ("ok" if difference == 0 else "partial")
        reason = (
            "terminal_tool_count_unavailable"
            if difference is None
            else None
            if difference == 0
            else "unmatched_tool_calls"
            if unmatched
            else "terminal_count_mismatch_unresolved"
        )
        tool_reconciliation[side] = {
            "terminal_tool_calls": terminal,
            **counts,
            "difference": difference,
            "status": status,
            "reason": reason,
        }
    unknown = sum(x["status"] == "unknown" for x in joins)
    issues = list(dict.fromkeys(tool["issues"] + risk["issues"]))
    return {
        "home": by_side["home"],
        "away": by_side["away"],
        "issues": issues,
        "tool_choice_condition": tool["tool_choice_condition"],
        "definitions": DEFINITIONS,
        "luck_evidence": risk["luck_evidence"],
        "counts": {"home": tool["home"]["counts"], "away": tool["away"]["counts"]},
        "joins": {
            "action_outcomes": joins,
            "action_outcome_rate": _metric(sum(known), len(known), unit="rate"),
            "engine_outcome_events": _metric(sum(bool(x.get("engine_outcome")) for x in resolved), 1),
            "turnover_outcomes": _metric(
                sum(bool(x.get("engine_outcome", {}).get("turnover")) for x in resolved), 1
            ),
            "touchdown_outcomes": _metric(
                sum(bool(x.get("engine_outcome", {}).get("touchdown")) for x in resolved), 1
            ),
            "action_starts": _metric(action_starts, 1),
            "attempted_primitives": _metric(primitives, 1),
            "action_records": _metric(action_total, 1),
            "resolved_outcomes": _metric(len(resolved), 1),
            "unknown_outcomes": _metric(unknown, 1),
            "ambiguous_outcomes": _metric(ambiguous, 1),
            "unmatched_calls": {
                s: {
                    "unmatched_calls": _metric(tool["join_audit"][s]["unmatched_calls"], 1),
                    "unexecuted_batch_tail_calls": tool["home"]["counts"]["unexecuted_batch_tail_calls"]
                    if s == "home"
                    else tool["away"]["counts"]["unexecuted_batch_tail_calls"],
                    "reflection_only_call_events": _metric(
                        tool["join_audit"][s]["reflection_only_call_events"], 1
                    ),
                }
                for s in ("home", "away")
            },
            "unmatched_tool_results": _metric(tool["join_audit"]["unmatched_tool_results"], 1),
            "harness_errors": _metric(sum(r.get("type") == "harness_error" for r in compact), 1),
            "tool_count_reconciliation": tool_reconciliation,
        },
    }
