"""Current-protocol reliability sensitivity subsets."""


def _fallback_count(match, side):
    meta = match.get("meta") if isinstance(match.get("meta"), dict) else {}
    counts = meta.get("provider_fallback")
    if not isinstance(counts, dict) or set(counts) != {"home", "away"}:
        return None
    value = counts[side]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _instrumented(match):
    return _fallback_count(match, "home") is not None and _fallback_count(match, "away") is not None


def select(matches, view="overall"):
    matches = list(matches)
    if view in ("overall", "default"):
        return matches
    if view == "admissible":
        return [m for m in matches if m.get("admissible") is True]
    if view == "instrumented":
        return [m for m in matches if m.get("admissible") is True and _instrumented(m)]
    if view in ("provider_clean", "no_intervention", "no_recorded_provider_intervention"):
        return [
            m
            for m in matches
            if m.get("admissible") is True
            and _instrumented(m)
            and _fallback_count(m, "home") == 0
            and _fallback_count(m, "away") == 0
        ]
    raise ValueError(f"unknown view: {view}")


def summary(matches, view):
    matches = list(matches)
    selected = select(matches, view)
    admitted = select(matches, "admissible")
    missing = sum("provider_fallback" not in (m.get("meta") or {}) for m in admitted)
    instrumented = select(admitted, "instrumented")
    ids = {m[s] for m in selected for s in ("home_model", "away_model")}
    return {
        "view": view,
        "matches": selected,
        "games": len(selected),
        "models": len(ids),
        "excluded_games": len(matches) - len(selected),
        "missing": missing,
        "malformed": len(admitted) - len(instrumented) - missing,
        "interventions": len(instrumented) - len(select(instrumented, "provider_clean")),
        "missing_or_inconsistent_provider_records": sum(
            1 for m in matches if m.get("admissible") is True and not _instrumented(m)
        ),
    }
