"""One-pass normalization of native BotBowl replay frames."""


def _side_for(team_id, ids):
    if team_id is None:
        return None
    if ids.get("home") is not None and team_id == ids["home"]:
        return "home"
    if ids.get("away") is not None and team_id == ids["away"]:
        return "away"
    return None


def _progress(side, x, bounds, board=None):
    if side not in ("home", "away") or not isinstance(x, (int, float)):
        return None
    lo, hi = bounds["min_x"], bounds["max_x"]
    if hi <= lo:
        return None
    end_x = {"HOME_TOUCHDOWN": [], "AWAY_TOUCHDOWN": []}
    for row in board or []:
        for pos, tile in enumerate(row):
            if tile in end_x:
                end_x[tile].append(pos)
    own = end_x["HOME_TOUCHDOWN" if side == "home" else "AWAY_TOUCHDOWN"]
    opp = end_x["AWAY_TOUCHDOWN" if side == "home" else "HOME_TOUCHDOWN"]
    # Use the arena's tagged end-zones when available; standard orientation is fallback only.
    if own and opp and (sum(own) / len(own)) != (sum(opp) / len(opp)):
        toward_left = sum(opp) / len(opp) < sum(own) / len(own)
    else:
        toward_left = side == "home"
    return max(0.0, min(1.0, (hi - x) / (hi - lo) if toward_left else (x - lo) / (hi - lo)))


def _direction(side, board):
    xs = {"HOME_TOUCHDOWN": [], "AWAY_TOUCHDOWN": []}
    for row in board:
        for x, tile in enumerate(row):
            if tile in xs:
                xs[tile].append(x)
    own, target = (
        xs["HOME_TOUCHDOWN" if side == "home" else "AWAY_TOUCHDOWN"],
        xs["AWAY_TOUCHDOWN" if side == "home" else "HOME_TOUCHDOWN"],
    )
    if own and target and sum(own) != sum(target):
        return "left" if sum(target) < sum(own) else "right"
    return "left" if side == "home" else "right"


def decode_frame(frame, index=0):
    """Normalize one game JSON snapshot; unknown fields remain explicitly unknown."""
    state = frame.get("state") or {}
    teams = {s: state.get(s + "_team") or {} for s in ("home", "away")}
    ids = {s: teams[s].get("team_id") for s in teams}
    board = (state.get("pitch") or {}).get("board") or []
    height = len(board)
    width = max((len(row) for row in board), default=0)
    bounds = {
        "min_x": 1 if width > 2 else 0,
        "max_x": width - 2 if width > 2 else max(0, width - 1),
        "min_y": 1 if height > 2 else 0,
        "max_y": height - 2 if height > 2 else max(0, height - 1),
    }
    players = {}
    for side, team in teams.items():
        for pid, player in (team.get("players_by_id") or {}).items():
            p = player.get("position")
            if p and isinstance(p.get("x"), (int, float)) and isinstance(p.get("y"), (int, float)):
                players[pid] = {"side": side, "x": p["x"], "y": p["y"]}
    balls = (state.get("pitch") or {}).get("balls") or []
    carrier = None
    ball_pos = None
    reported_carried = False
    for ball in balls:
        pos = ball.get("position")
        if not pos:
            continue
        ball_pos = {"x": pos.get("x"), "y": pos.get("y")}
        if ball.get("is_carried"):
            reported_carried = True
            # Engine snapshots can mark a carried ball on_ground too. Match location to player.
            carrier = next(
                (
                    dict(v, player_id=pid)
                    for pid, v in players.items()
                    if v["x"] == pos.get("x") and v["y"] == pos.get("y")
                ),
                None,
            )
            break
    score = {s: (teams[s].get("state") or {}).get("score") for s in teams}
    progress = {
        s: _progress(s, carrier["x"], bounds, board) if carrier and carrier["side"] == s else None
        for s in teams
    }
    receiver_id = state.get("receiving_this_drive")
    receiver = _side_for(receiver_id, ids)
    drive_key = (
        [state.get("half"), state.get("kicking_this_drive"), receiver_id]
        if state.get("kicking_this_drive") and receiver_id
        else None
    )
    report_types = [r.get("outcome_type") for r in state.get("reports") or [] if isinstance(r, dict)]
    if state.get("game_over"):
        phase = "over"
    elif state.get("round", 0) == 0 or (report_types and report_types[-1] == "SETUP_DONE"):
        phase = "setup"
    elif carrier is None and reported_carried:
        phase = "ambiguous_control"
    elif balls and not carrier:
        phase = "loose_ball"
    else:
        phase = "play"
    return {
        "index": index,
        "half": state.get("half"),
        "round": state.get("round"),
        "active_team": _side_for(state.get("current_team_id"), ids),
        "team_turn": {s: (teams[s].get("state") or {}).get("turn") for s in teams},
        "score": score,
        "phase": phase,
        "pitch_bounds": bounds,
        "team_ids": ids,
        "team_direction": {s: _direction(s, board) for s in teams},
        "receiver": receiver,
        "receiver_id": receiver_id,
        "drive_key": drive_key,
        "carrier": carrier,
        "carrier_ambiguous": reported_carried and carrier is None,
        "ball": ball_pos,
        "loose_ball": bool(balls) and carrier is None and not reported_carried,
        "progress": progress,
        "reports": state.get("reports") or [],
        "raw": frame,
    }


def decode_frames(frames):
    """Decode each supplied full frame exactly once, retaining input order."""
    return [decode_frame(frame, i) for i, frame in enumerate(frames)]
