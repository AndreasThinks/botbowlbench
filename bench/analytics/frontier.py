"""Observed cost/strength frontier; uncertain spend is not imputed."""

import math


def frontier(rows, min_games=8):
    eligible = [
        r
        for r in rows
        if isinstance(r.get("cost"), (int, float))
        and not isinstance(r.get("cost"), bool)
        and math.isfinite(r["cost"])
        and r["cost"] >= 0
        and isinstance(r.get("cost_games"), int)
        and not isinstance(r.get("cost_games"), bool)
        and r["cost_games"] >= min_games
        and isinstance(r.get("elo"), (int, float))
        and not isinstance(r.get("elo"), bool)
        and math.isfinite(r["elo"])
    ]
    result = []
    for a in eligible:
        dominated = any(
            b is not a
            and b["cost"] <= a["cost"]
            and b["elo"] >= a["elo"]
            and (b["cost"] < a["cost"] or b["elo"] > a["elo"])
            for b in eligible
        )
        result.append(
            {
                "id": a["id"],
                "cost": a["cost"],
                "elo": a["elo"],
                "cost_games": a["cost_games"],
                "lo": a.get("lo"),
                "hi": a.get("hi"),
                "frontier": not dominated,
            }
        )
    free = [
        r
        for r in rows
        if isinstance(r.get("cost"), (int, float))
        and not isinstance(r.get("cost"), bool)
        and math.isfinite(r["cost"])
        and r["cost"] == 0
    ]
    return {
        "paid": [r for r in result if r["cost"] > 0],
        "free": free,
        "omitted": sum(1 for r in rows if r not in eligible and r not in free),
    }
