"""Segment kickoff-to-score/half drives and confirmed spells of ball control."""


def _num_score(f, side):
    v = (f.get("score") or {}).get(side)
    return v if isinstance(v, (int, float)) else None


def _close_pos(drive, end, reason):
    p = drive.get("_possession")
    if p is None:
        return
    p["end"] = end
    p["reason"] = reason
    p["complete"] = reason in ("touchdown", "turnover", "half_end", "drive_reset", "defensive_score")
    if p.get("initial_progress") is not None and p.get("end_progress") is not None:
        p["progression"] = p["end_progress"] - p["initial_progress"]
    if p.get("initial_progress") is not None and p.get("peak_progress") is not None:
        p["peak_advance"] = p["peak_progress"] - p["initial_progress"]
    drive["_possession"] = None


def _public_drive(d):
    out = {k: v for k, v in d.items() if not k.startswith("_")}
    if d.get("_possession") is not None:
        p = dict(d["_possession"])
        p["reason"] = "censored"
        p["complete"] = False
        out["possessions"].append(p)
    return out


def build_drives(frames, match=None):
    """Build conservative drive and possession records from normalized observations."""
    frames = list(frames)
    drives, current, last = [], None, None
    turn_ends, seen_turns = [], set()
    drive_number, blocked_drive_key = 0, None

    def finish(end, reason):
        nonlocal current
        if current is not None:
            _close_pos(current, end, reason)
            current["end"] = end
            current["reason"] = reason
            current["resolved"] = reason != "censored"
            drives.append(_public_drive(current))
            current = None

    for seq, f in enumerate(frames):
        idx = f.get("index", seq)
        if not isinstance(idx, int):
            idx = seq
        f = dict(f, index=idx)
        half = f.get("half")
        carrier = f.get("carrier") or None
        owner = carrier.get("side") if carrier else None
        drive_key, receiver = f.get("drive_key"), f.get("receiver")
        if drive_key is None and receiver is not None:
            drive_key = [half, receiver]
        if blocked_drive_key is not None and drive_key != blocked_drive_key:
            blocked_drive_key = None
        changed_score, scorer = False, None
        if last is not None:
            for s in ("home", "away"):
                before, after = _num_score(last, s), _num_score(f, s)
                if before is not None and after is not None and after > before:
                    changed_score, scorer = True, s
            if current is not None and idx > last["index"] + 1:
                blocked_drive_key = current.get("drive_key")
                finish(last["index"], "censored")
            elif current is not None and half != current["half"]:
                finish(last["index"], "half_end")
            elif (
                current is not None
                and drive_key is not None
                and current.get("drive_key") is not None
                and drive_key != current["drive_key"]
            ):
                finish(last["index"], "drive_reset")

        if (
            current is None
            and not changed_score
            and f.get("phase") != "over"
            and drive_key is not None
            and drive_key != blocked_drive_key
        ):
            drive_number += 1
            current = {
                "start": idx,
                "end": idx,
                "side": receiver,
                "half": half,
                "reason": "open",
                "resolved": False,
                "sequence": drive_number,
                "drive": drive_number,
                "drive_key": list(drive_key) if isinstance(drive_key, (list, tuple)) else drive_key,
                "start_progress": None,
                "entry_progress": None,
                "end_progress": None,
                "peak_progress": None,
                "score_change": {"home": 0, "away": 0},
                "possessions": [],
                "first_control": None,
                "first_control_frame": None,
                "_start_frame": f,
                "_possession": None,
            }
        if current is not None:
            current["end"] = idx
            if current["side"] is None and receiver:
                current["side"] = receiver
            pval = (f.get("progress") or {}).get(owner) if owner else None
            if owner and owner == current.get("side") and pval is not None:
                if current["start_progress"] is None:
                    current["start_progress"] = pval
                    current["entry_progress"] = pval
                current["end_progress"] = pval
                current["peak_progress"] = max(
                    current["peak_progress"] if current["peak_progress"] is not None else pval, pval
                )
            if owner:
                if current["first_control"] is None:
                    current["first_control"], current["first_control_frame"] = owner, idx
                if current["_possession"] is None:
                    p = {
                        "sequence": len(current["possessions"]) + 1,
                        "side": owner,
                        "start": idx,
                        "end": idx,
                        "reason": "open",
                        "complete": False,
                        "recoveries": 0,
                        "losses": 0,
                        "takeaways": 0,
                        "initial_progress": pval,
                        "end_progress": pval,
                        "peak_progress": pval,
                        "progression": None,
                        "peak_advance": None,
                        "scoring_zone_entry": bool(pval is not None and pval >= 0.75),
                    }
                    current["possessions"].append(p)
                    current["_possession"] = p
                elif current["_possession"]["side"] != owner:
                    p = current["_possession"]
                    _close_pos(current, p["end"], "turnover")
                    p["losses"] += 1
                    newp = {
                        "sequence": len(current["possessions"]) + 1,
                        "side": owner,
                        "start": idx,
                        "end": idx,
                        "reason": "open",
                        "complete": False,
                        "recoveries": 0,
                        "losses": 0,
                        "takeaways": 1,
                        "initial_progress": pval,
                        "end_progress": pval,
                        "peak_progress": pval,
                        "progression": None,
                        "peak_advance": None,
                        "scoring_zone_entry": bool(pval is not None and pval >= 0.75),
                    }
                    current["possessions"].append(newp)
                    current["_possession"] = newp
                else:
                    p = current["_possession"]
                    if current.get("_loose_owner") == owner:
                        p["recoveries"] += 1
                        current["_loose_owner"] = None
                    p["end"] = idx
                    if pval is not None:
                        p["end_progress"] = pval
                        p["peak_progress"] = max(
                            p["peak_progress"] if p["peak_progress"] is not None else pval, pval
                        )
                        p["scoring_zone_entry"] |= pval >= 0.75
                    current["end_progress"] = pval
                    if pval is not None:
                        current["peak_progress"] = max(
                            current["peak_progress"] if current["peak_progress"] is not None else pval,
                            pval,
                        )
            elif f.get("loose_ball") and current.get("_possession") is not None:
                current["_loose_owner"] = current["_possession"]["side"]
            elif f.get("carrier_ambiguous"):
                current["ambiguous_control"] = True
                if current.get("_possession") is not None:
                    _close_pos(current, current["_possession"]["end"], "censored")
        if changed_score and current is not None:
            current["score_change"] = {
                s: (_num_score(f, s) or 0) - (_num_score(current["_start_frame"], s) or 0)
                for s in ("home", "away")
            }
            p = current.get("_possession")
            if p is not None:
                p["scored"] = p["side"] == scorer
                _close_pos(current, idx, "touchdown" if p["side"] == scorer else "defensive_score")
            finish(idx, "touchdown" if scorer == current["side"] else "defensive_score")
        if last is not None and last.get("half") == half and last.get("round", 0) != 0:
            old_turn, new_turn = last.get("team_turn") or {}, f.get("team_turn") or {}
            for s in ("home", "away"):
                before, after = old_turn.get(s), new_turn.get(s)
                key = (half, s, before)
                if (
                    isinstance(before, int)
                    and isinstance(after, int)
                    and after > before
                    and key not in seen_turns
                ):
                    seen_turns.add(key)
                    last_owner = (last.get("carrier") or {}).get("side")
                    loose = bool(last.get("loose_ball"))
                    turn_ends.append(
                        {
                            "index": last["index"],
                            "half": half,
                            "side": last_owner if last_owner in ("home", "away") else None,
                            "loose_ball": loose,
                            "unknown": last_owner is None and not loose,
                        }
                    )
        last = f
    if current is not None:
        final = frames[-1] if frames else {}
        finish(last["index"], "half_end" if final.get("phase") == "over" else "censored")
    return {"drives": drives, "turn_ends": turn_ends}
