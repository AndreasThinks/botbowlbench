"""Retain opportunity counts; never average per-game percentages."""

from collections import defaultdict

SIDES = ("home", "away")
VIEWS = ("overall", "admissible", "instrumented", "provider_clean")
VERSIONS = dict(schema=1, football=1, risk=2, tools=1, strength=1)


def totals(games, extracted):
    by_model = defaultdict(list)
    units = {}
    for m in games:
        for s in SIDES:
            metrics = extracted[m["id"]][s]
            by_model[m[s + "_model"]].append(metrics)
            for k, v in metrics.items():
                units[k] = v["unit"]
    outputs = {i: {} for i in by_model}
    for k, unit in sorted(units.items()):
        for i, rows in by_model.items():
            observed = [
                r[k]
                for r in rows
                if k in r
                and r[k]["status"] in ("ok", "partial")
                and r[k]["num"] is not None
                and r[k]["den"] is not None
            ]
            num = sum(v["num"] for v in observed)
            den = sum(v["den"] for v in observed)
            partial = len(observed) < len(rows) or any(v["status"] == "partial" for v in observed)
            value = (num if unit == "count" else num / den) if den else None
            status = (
                ("partial" if partial else "ok")
                if den
                else (
                    "not_applicable"
                    if observed or any(r.get(k, {}).get("status") == "not_applicable" for r in rows)
                    else "missing"
                )
            )
            outputs[i][k] = dict(
                unit=unit,
                num=num if observed else None,
                den=den if observed else None,
                value=value,
                status=status,
                observed=len(observed),
                eligible=len(rows),
                percentile=None,
            )
        values = [r[k] for r in outputs.values() if r[k]["value"] is not None and r[k]["observed"] >= 8]
        if len(values) > 1:
            for r in values:
                r["percentile"] = sum(
                    (v["value"] < r["value"]) + 0.5 * (v["value"] == r["value"]) for v in values
                ) / len(values)
                r["cohort"] = len(values)
    return outputs, units
