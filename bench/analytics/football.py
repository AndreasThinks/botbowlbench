"""Football metrics from normalized replay frames with explicit evidence coverage."""

from bench.analytics.drives import build_drives
from bench.analytics.frames import decode_frame

DEFINITIONS = {
    "initial_acquisition": (
        'Receiving drives with known first control established by the receiving side / receiving '
        'drives with known first control.'
    ),
    "initial_acquisition_coverage": "Receiving drives with observed first control / all observed receiving drives.",
    "progression": (
        'Mean terminal minus initial normalized field position across complete possessions; '
        'progress uses last controlled square, not an opponent return.'
    ),
    "peak_advance": "Mean peak normalized advance from initial control across complete possessions.",
    "drive_conversion": "Receiving drives ending in a receiving-team touchdown / resolved receiving drives.",
    "drive_count": (
        'Count of kickoff-to-score/half drive observations; censored drives remain included as '
        'observed segments.'
    ),
    "possession_count": "Count of confirmed carrier-controlled possession spells.",
    "defensive_score_count": "Confirmed opponent touchdowns scored during this side's receiving drive.",
    "defensive_stop_takeaways": "Resolved opposing receiving drives ended by this side's confirmed takeover.",
    "drive_expiry_count": "Resolved opposing receiving drives ending at half expiry without a receiving touchdown.",
    "possession_conversion": "Complete possessions ending in own-team touchdown / complete possessions.",
    "scoring_zone_conversion": (
        'Scoring possessions / complete possessions that reached the final quarter; at most one '
        'entry per possession.'
    ),
    "defensive_stops": (
        'Resolved opposing receiving drives that did not end in a receiving-team touchdown / '
        'resolved opposing receiving drives.'
    ),
    "defensive_takeaways": "Confirmed transfers to this side from an opponent's possession.",
    "possession_losses": "Confirmed transfers away from this side's possession.",
    "loose_ball_recoveries": "Confirmed same-side recoveries after a loose-ball observation.",
    "turn_end_home_control": (
        'Share of identifiable normal team-turn-end observations with home control; not time '
        'possession.'
    ),
    "turn_end_away_control": (
        'Share of identifiable normal team-turn-end observations with away control; not time '
        'possession.'
    ),
    "turn_end_loose_ball": "Share of identifiable normal team-turn-end observations with a loose ball.",
    "turn_end_unknown": "Share of identifiable normal team-turn-end observations whose control state is unavailable.",
    "turn_end_observations": "Number of identifiable normal team-turn-end observations used for control shares.",
    "turn_end_known_coverage": (
        'Share of turn-end observations with positively identified home or away carrier control.'
    ),
}


def _metric(num=None, den=None, status="ok", unit="rate", reason=None):
    val = num / den if status in ("ok", "partial") and den not in (None, 0) and num is not None else None
    return {"num": num, "den": den, "value": val, "status": status, "unit": unit, "reason": reason}


def _count(n, status="ok", reason=None):
    return _metric(n, 1, status, "count", reason)


def _rate(n, d, status, reason=None):
    if d == 0 and status in ("ok", "partial"):
        return _metric(None, 0, "missing", "rate", reason or "zero_denominator")
    return _metric(n, d, status, "rate", reason)


def _sum_score(drives, side):
    return sum(d.get("score_change", {}).get(side, 0) for d in drives)


def analyse(frames, match):
    """Analyse raw engine frames (or already-normalized frames) exactly once."""
    raw = list(frames)
    normalized = [
        decode_frame(f, i) if isinstance(f, dict) and "state" in f else f for i, f in enumerate(raw)
    ]
    built = build_drives(normalized, match)
    drives, turns = built["drives"], built["turn_ends"]
    issues = []
    if any(d["reason"] == "censored" for d in drives):
        issues.append("censored_drive")
    if not drives:
        issues.append("no_confirmed_drive")
    if any(f.get("carrier_ambiguous") for f in normalized):
        issues.append("ambiguous_carrier")
    if raw and normalized[-1].get("phase") != "over" and match.get("status") == "completed":
        issues.append("missing_terminal_frame")
    have_final_score = bool(normalized) and all(
        isinstance(match.get(s + "_score"), (int, float)) for s in ("home", "away")
    )
    score_ok = (
        all(_sum_score(drives, s) == match.get(s + "_score") for s in ("home", "away"))
        if have_final_score
        else None
    )
    if score_ok is False:
        issues.append("score_reconciliation")
    score_status = "missing" if score_ok is None else ("ok" if score_ok else "invalid")
    metrics = {s: {} for s in ("home", "away")}
    for side in metrics:
        receiving = [d for d in drives if d.get("side") == side]
        resolved_receiving = [
            d
            for d in receiving
            if d.get("resolved")
            and d.get("reason") != "censored"
            and d.get("first_control") in ("home", "away")
        ]
        metrics[side]["drive_count"] = _count(
            len(receiving), "partial" if any(d.get("reason") == "censored" for d in receiving) else "ok"
        )
        known_acq = [d for d in receiving if d.get("first_control") in ("home", "away")]
        acquired = sum(d.get("first_control") == side for d in known_acq)
        metrics[side]["initial_acquisition"] = _rate(
            acquired, len(known_acq), "ok" if known_acq else "missing", "no_known_first_control"
        )
        acq_coverage = (
            "partial" if len(known_acq) < len(receiving) else ("ok" if receiving else "missing")
        )
        metrics[side]["initial_acquisition_coverage"] = _rate(
            len(known_acq), len(receiving), acq_coverage, None if receiving else "no_receiving_drives"
        )
        poss = [p for d in drives for p in d.get("possessions", []) if p.get("side") == side]
        incomplete_evidence = any(
            d.get("reason") == "censored" or d.get("ambiguous_control") for d in drives
        )
        possession_count_status = "partial" if incomplete_evidence else ("ok" if poss else "missing")
        metrics[side]["possession_count"] = _count(
            len(poss),
            possession_count_status,
            "censored_or_ambiguous_span"
            if incomplete_evidence
            else (None if poss else "no_confirmed_possession"),
        )
        complete = [p for p in poss if p.get("complete") and p.get("reason") != "censored"]
        progression = [
            p["progression"] for p in complete if isinstance(p.get("progression"), (int, float))
        ]
        peaks = [p["peak_advance"] for p in complete if isinstance(p.get("peak_advance"), (int, float))]
        progression_status = (
            "partial"
            if progression and len(complete) < len(poss)
            else ("ok" if progression else ("partial" if poss else "missing"))
        )
        peak_status = (
            "partial"
            if peaks and len(complete) < len(poss)
            else ("ok" if peaks else ("partial" if poss else "missing"))
        )
        metrics[side]["progression"] = _metric(
            sum(progression) if progression else None,
            len(progression),
            progression_status,
            "mean",
            None if progression else "incomplete_control_endpoints",
        )
        metrics[side]["peak_advance"] = _metric(
            sum(peaks) if peaks else None,
            len(peaks),
            peak_status,
            "mean",
            None if peaks else "incomplete_control_endpoints",
        )
        receiving_status = (
            score_status
            if score_status in ("invalid", "missing")
            else ("partial" if len(resolved_receiving) < len(receiving) else "ok")
        )
        scoring_drives = sum(
            d.get("reason") == "touchdown"
            and d.get("side") == side
            and d.get("score_change", {}).get(side, 0) > 0
            for d in resolved_receiving
        )
        metrics[side]["drive_conversion"] = _rate(
            scoring_drives,
            len(resolved_receiving),
            receiving_status if resolved_receiving else "missing",
            None if resolved_receiving else "no_resolved_receiving_drives",
        )
        score_poss = sum(p.get("scored") is True for p in complete)
        possession_status = (
            score_status
            if score_status in ("invalid", "missing")
            else ("partial" if len(complete) < len(poss) else "ok")
        )
        metrics[side]["possession_conversion"] = _rate(
            score_poss,
            len(complete),
            possession_status if complete else "missing",
            None if complete else "no_complete_possessions",
        )
        zone = [p for p in complete if p.get("scoring_zone_entry")]
        zone_scores = sum(p.get("scored") is True for p in zone)
        metrics[side]["scoring_zone_conversion"] = _rate(
            zone_scores,
            len(zone),
            possession_status if zone else "missing",
            None if zone else "no_complete_scoring_zone_entries",
        )
        opposing_all = [d for d in drives if d.get("side") in ("home", "away") and d.get("side") != side]
        opposing = [
            d for d in opposing_all if d.get("resolved") and d.get("first_control") in ("home", "away")
        ]
        stops = sum(d.get("reason") != "touchdown" for d in opposing)
        defensive_status = (
            score_status
            if score_status in ("invalid", "missing")
            else ("partial" if len(opposing) < len(opposing_all) else "ok")
        )
        metrics[side]["defensive_stops"] = _rate(
            stops,
            len(opposing),
            defensive_status if opposing else "missing",
            None if opposing else "no_resolved_opposing_drives",
        )
        stop_takeaways = sum(
            any(p.get("side") == side and p.get("takeaways", 0) > 0 for p in d.get("possessions", []))
            for d in opposing
        )
        metrics[side]["defensive_stop_takeaways"] = _count(
            stop_takeaways,
            defensive_status if opposing_all else "missing",
            None if opposing_all else "no_opposing_receiving_drives",
        )
        score_count = sum(
            d.get("reason") == "defensive_score" and d.get("score_change", {}).get(side, 0) > 0
            for d in drives
        )
        score_count_status = (
            "missing"
            if not drives
            else (
                "invalid"
                if score_status == "invalid"
                else ("partial" if incomplete_evidence else score_status)
            )
        )
        metrics[side]["defensive_score_count"] = _count(
            score_count, score_count_status, None if drives else "no_observed_drives"
        )
        expiry_count = sum(
            d.get("reason") == "half_end"
            and d.get("side") != side
            and d.get("first_control") in ("home", "away")
            for d in drives
        )
        metrics[side]["drive_expiry_count"] = _count(
            expiry_count,
            defensive_status if opposing_all else "missing",
            None if opposing_all else "no_opposing_receiving_drives",
        )
        losses = sum(
            p.get("losses", 0) for d in drives for p in d.get("possessions", []) if p.get("side") == side
        )
        takeaways = sum(
            p.get("takeaways", 0)
            for d in drives
            for p in d.get("possessions", [])
            if p.get("side") == side
        )
        recoveries = sum(
            p.get("recoveries", 0)
            for d in drives
            for p in d.get("possessions", [])
            if p.get("side") == side
        )
        metrics[side]["possession_losses"] = _count(
            losses,
            possession_count_status,
            "censored_or_ambiguous_span"
            if incomplete_evidence
            else (None if poss else "no_confirmed_possession"),
        )
        metrics[side]["defensive_takeaways"] = _count(
            takeaways,
            possession_count_status,
            "censored_or_ambiguous_span"
            if incomplete_evidence
            else (None if poss else "no_confirmed_possession"),
        )
        metrics[side]["loose_ball_recoveries"] = _count(
            recoveries,
            possession_count_status,
            "censored_or_ambiguous_span"
            if incomplete_evidence
            else (None if poss else "no_confirmed_possession"),
        )
        total = len(turns)
        known = sum(t["side"] in ("home", "away") or t["loose_ball"] for t in turns)
        metrics[side]["turn_end_observations"] = _count(total)
        for key, pred in (
            ("turn_end_home_control", lambda t: t["side"] == "home"),
            ("turn_end_away_control", lambda t: t["side"] == "away"),
            ("turn_end_loose_ball", lambda t: t["loose_ball"]),
        ):
            metrics[side][key] = _rate(
                sum(pred(t) for t in turns),
                known,
                "ok" if known else "missing",
                None if known else "no_known_turn_end_control",
            )
        metrics[side]["turn_end_unknown"] = _rate(
            sum(t["unknown"] for t in turns),
            total,
            "ok" if total else "missing",
            None if total else "no_identifiable_turn_ends",
        )
        metrics[side]["turn_end_known_coverage"] = _rate(
            known, total, "ok" if total else "missing", None if total else "no_identifiable_turn_ends"
        )
    if not turns:
        issues.append("turn_end_unobservable")
    return {"home": metrics["home"], "away": metrics["away"], "issues": issues, "drives": drives}
