"""Risk ordering diagnostics; these are descriptive, not quality scores."""


def order_counts(probabilities):
    safe = risky = tied = 0
    for i, first in enumerate(probabilities):
        for later in probabilities[i + 1 :]:
            if first is None or later is None:
                continue
            safe += first > later
            risky += first < later
            tied += first == later
    return safe, risky, tied


def _metric(num, den, unit="rate", status=None):
    return {
        "num": num,
        "den": den,
        "value": (num / den if den else None),
        "status": status or ("ok" if den else "missing"),
        "unit": unit,
        "reason": None if den else "no_informative_evidence",
    }


def _count(value):
    if value is None:
        return {
            "num": None,
            "den": None,
            "value": None,
            "status": "missing",
            "unit": "count",
            "reason": "source_count_missing",
        }
    return {"num": value, "den": 1, "value": value, "status": "ok", "unit": "count", "reason": None}


def _legacy(value):
    return {
        "num": None,
        "den": None,
        "value": value,
        "status": "partial" if value is not None else "missing",
        "unit": "rate",
        "reason": "stored_rate_denominator_unavailable" if value is not None else "stored_rate_missing",
    }


def analyse(records, match):
    """Order pre-action success estimates within a team turn and retain ties separately."""
    actions = [r for r in records if r.get("type") == "action"]
    groups = {}
    for r in actions:
        p = r.get("success_probability", r.get("success_est", r.get("probability")))
        if not isinstance(p, (int, float)) or isinstance(p, bool) or not 0 <= p <= 1:
            continue
        key = (r.get("side"), r.get("half"), r.get("turn"))
        if any(v is None for v in key):
            continue
        groups.setdefault(key, []).append((r, float(p)))
    safe = risky = tied = 0
    informative_turns = set()
    turns = []
    for key, rows in groups.items():
        counts = order_counts([p for _, p in rows])
        safe += counts[0]
        risky += counts[1]
        tied += counts[2]
        if counts[0] + counts[1]:
            informative_turns.add(key)
        turns.append(
            {
                "side": key[0],
                "half": key[1],
                "turn": key[2],
                "safe": counts[0],
                "risky": counts[1],
                "tied": counts[2],
                "actions": len(rows),
            }
        )
    denominator = safe + risky
    stats = {s: (match.get(s + "_stats") or {}) for s in ("home", "away")}
    legacy = {s: stats[s].get("safe_first_rate") for s in stats}
    # Cross-activation comparison excludes pairs within the same activation.
    cross = [0, 0, 0]
    by_key = {}
    for r in actions:
        p = r.get("success_probability", r.get("success_est", r.get("probability")))
        if isinstance(p, (int, float)) and not isinstance(p, bool) and 0 <= p <= 1:
            key = (r.get("side"), r.get("half"), r.get("turn"))
            if any(v is None for v in key):
                continue
            by_key.setdefault(key, []).append((r.get("activation", r.get("player_id")), float(p)))
    for rows in by_key.values():
        for i, (a, p) in enumerate(rows):
            for b, q in rows[i + 1 :]:
                if a is not None and b is not None and a != b:
                    cross[0] += p > q
                    cross[1] += p < q
                    cross[2] += p == q
    contextual = {"desperation": [0, 0, 0], "normal": [0, 0, 0]}
    contextual_by_side = {s: {"desperation": [0, 0, 0], "normal": [0, 0, 0]} for s in ("home", "away")}
    context_unknown = 0
    context_unknown_by_side = {s: 0 for s in ("home", "away")}
    context_groups = {}
    for r in actions:
        p = r.get("success_probability", r.get("success_est", r.get("probability")))
        if not isinstance(p, (int, float)) or isinstance(p, bool) or not 0 <= p <= 1:
            continue
        diff = r.get("score_diff", r.get("score_difference", r.get("score_delta")))
        remaining = r.get("remaining_turns", r.get("turns_remaining"))
        if (
            not isinstance(diff, (int, float))
            or isinstance(diff, bool)
            or not isinstance(remaining, (int, float))
            or isinstance(remaining, bool)
        ):
            context_unknown += 1
            side = r.get("side")
            if side in context_unknown_by_side:
                context_unknown_by_side[side] += 1
            continue
        category = "desperation" if remaining <= 1 and diff < 0 else "normal"
        key = (category, r.get("side"), r.get("half"), r.get("turn"))
        context_groups.setdefault(key, []).append(float(p))
    for (category, side, _, _), values in context_groups.items():
        counts = order_counts(values)
        for i in range(3):
            contextual[category][i] += counts[i]
            if side in contextual_by_side:
                contextual_by_side[side][category][i] += counts[i]
    issues = []
    if any(len(v) <= 1 for v in groups.values()):
        issues.append("short_turn_evidence")
    if any(len(v) >= 4 for v in groups.values()):
        issues.append("unusually_long_turn")
    if any(
        a is not None and a == b
        for rows in by_key.values()
        for i, (a, _) in enumerate(rows)
        for b, _ in rows[i + 1 :]
    ):
        issues.append("same_activation_dependency")
    if any(r.get("turnover") or r.get("turnover_censored") for r in actions) or any(
        r.get("turnover") is True for r in records if r.get("type") == "action_outcome"
    ):
        issues.append("turnover_censoring")
    luck_keys = ("avg_risky_success", "safe_first_rate", "risk_taking", "turnovers")
    outcome_rows = [r for r in records if r.get("type") == "action_outcome"]
    observed_rolls = sum(
        any(k in r for k in ("roll", "rolls", "dice", "dice_result", "actual_success"))
        for r in outcome_rows
    )
    expected_estimates = sum(
        1
        for r in actions
        if isinstance(
            r.get("success_probability", r.get("success_est", r.get("probability"))), (int, float)
        )
        and not isinstance(
            r.get("success_probability", r.get("success_est", r.get("probability"))), bool
        )
    )
    by_side = {}
    for side in ("home", "away"):
        side_rows = [(key, rows) for key, rows in groups.items() if key[0] == side]
        side_safe = sum(order_counts([p for _, p in rows])[0] for _, rows in side_rows)
        side_risky = sum(order_counts([p for _, p in rows])[1] for _, rows in side_rows)
        side_tied = sum(order_counts([p for _, p in rows])[2] for _, rows in side_rows)
        side_turns = sum(
            bool(order_counts([p for _, p in rows])[0] + order_counts([p for _, p in rows])[1])
            for _, rows in side_rows
        )
        side_cross = [0, 0, 0]
        for key, rows in by_key.items():
            if key[0] != side:
                continue
            for i, (a, p) in enumerate(rows):
                for b, q in rows[i + 1 :]:
                    if a is not None and b is not None and a != b:
                        side_cross[0] += p > q
                        side_cross[1] += p < q
                        side_cross[2] += p == q
        side_stats = stats[side]
        by_side[side] = {
            "risk_order_v2": _metric(side_safe, side_safe + side_risky),
            "risk_informative_pairs": _count(side_safe + side_risky),
            "risk_ties": _count(side_tied),
            "risk_contributing_turns": _count(side_turns),
            "risk_concordant_pairs": _count(side_safe),
            "risk_discordant_pairs": _count(side_risky),
            "cross_activation_sensitivity": _metric(side_cross[0], side_cross[0] + side_cross[1]),
            "cross_activation_pairs": _count(sum(side_cross)),
            "turnover_cost": _count(side_stats.get("turnovers")),
            "safe_first_rate": _legacy(side_stats.get("safe_first_rate")),
            "final_turn_desperation": _metric(
                contextual_by_side[side]["desperation"][0],
                contextual_by_side[side]["desperation"][0] + contextual_by_side[side]["desperation"][1],
            ),
            "normal_play": _metric(
                contextual_by_side[side]["normal"][0],
                contextual_by_side[side]["normal"][0] + contextual_by_side[side]["normal"][1],
            ),
            "context_unknown_actions": _count(context_unknown_by_side[side]),
        }
    return {
        "risk_order_v2": _metric(safe, denominator),
        "safe_first_rate": legacy,
        "stored_safe_first_rate": legacy,
        "informative_pairs": denominator,
        "concordant": safe,
        "discordant": risky,
        "ties": tied,
        "informative_turns": len(informative_turns),
        "turns": turns,
        "cross_activation": _metric(cross[0], cross[0] + cross[1]),
        "cross_activation_pairs": sum(cross),
        "same_activation_pairs": sum(
            1
            for key, rows in by_key.items()
            for i, (a, _) in enumerate(rows)
            for b, _ in rows[i + 1 :]
            if a is not None and a == b
        ),
        "final_turn_desperation": {
            "rate": _metric(
                contextual["desperation"][0], contextual["desperation"][0] + contextual["desperation"][1]
            ),
            "concordant": contextual["desperation"][0],
            "discordant": contextual["desperation"][1],
            "ties": contextual["desperation"][2],
        },
        "normal_play": {
            "rate": _metric(contextual["normal"][0], contextual["normal"][0] + contextual["normal"][1]),
            "concordant": contextual["normal"][0],
            "discordant": contextual["normal"][1],
            "ties": contextual["normal"][2],
        },
        "context_unknown_actions": context_unknown,
        "turnover_cost": {s: stats[s].get("turnovers") for s in stats},
        "luck_evidence": {
            "available_match_fields": [k for k in luck_keys if any(k in stats[s] for s in stats)],
            "expected_success_estimates": expected_estimates,
            "engine_outcome_events": len(outcome_rows),
            "realized_roll_observations": observed_rolls,
            "outcome_joined": False,
            "score": None,
        },
        "by_side": by_side,
        "issues": issues,
    }
