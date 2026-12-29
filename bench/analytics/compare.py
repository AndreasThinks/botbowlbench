"""Safe, orientation-aware direct and common-opponent comparisons."""

from collections import defaultdict

DIRECT_FIELDS = ("id", "home_model", "away_model", "home_score", "away_score", "finished_at")


def compare(matches, a, b, *, probability=None):
    if a == b:
        raise ValueError("two distinct competitors required")
    matches = list(matches)
    direct = []
    split = {"a_home": 0, "a_away": 0}
    wdl = {"wins": 0, "draws": 0, "losses": 0}
    records = {a: defaultdict(lambda: [0.0, 0]), b: defaultdict(lambda: [0.0, 0])}
    for match in matches:
        home, away = match.get("home_model"), match.get("away_model")
        if {home, away} == {a, b}:
            direct.append({key: match.get(key) for key in DIRECT_FIELDS})
            a_side = "home" if home == a else "away"
            split["a_home" if a_side == "home" else "a_away"] += 1
            if match.get("winner") == "draw":
                wdl["draws"] += 1
            elif match.get("winner") == a_side:
                wdl["wins"] += 1
            else:
                wdl["losses"] += 1
        for model in (a, b):
            if model not in (home, away):
                continue
            side = "home" if home == model else "away"
            opponent = away if side == "home" else home
            score = 1.0 if match.get("winner") == side else 0.5 if match.get("winner") == "draw" else 0.0
            records[model][opponent][0] += score
            records[model][opponent][1] += 1
    common_ids = sorted(set(records[a]) & set(records[b]))
    common = [
        {
            "id": opponent,
            "a_games": records[a][opponent][1],
            "b_games": records[b][opponent][1],
            "a_score": records[a][opponent][0],
            "b_score": records[b][opponent][0],
        }
        for opponent in common_ids
    ]
    contrast = (
        (
            sum(row["a_score"] / row["a_games"] - row["b_score"] / row["b_games"] for row in common)
            / len(common)
        )
        if common
        else None
    )
    return {
        "a": a,
        "b": b,
        "probability": probability,
        "direct": direct,
        "common": common,
        "contrast": contrast,
        "side_split": split,
        "wdl": wdl,
    }
