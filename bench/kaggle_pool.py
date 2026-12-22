"""
The Kaggle benchmark's rating pool: who a model plays, and the rating it gets.

It works like the site's own ratings. The first models (``SEEDS``) all play each other, home and away. A model added
later plays ``OPPONENTS`` models spread from the top to the bottom of the current ratings, so its cost doesn't grow
with the pool. Ratings are the site's Bradley-Terry fit (bench/ratings.py) over every game in
``kaggle_task/results.jsonl``.

A Kaggle run only sees its own games, so that file is how games carry over: after a run,
``python -m bench.kaggle_pool <download folder>`` adds the run's games to it. A run plays only the games that are
missing from the file. One that was cut short can therefore be finished by running it again, and running a model whose
games are all there costs nothing and returns its rating in the current pool.

Kaggle's games never mix with the site's: they are shorter and Kaggle serves the models.
"""
import glob
import json
import os
import re
import sys
import zipfile
import zlib
from typing import Dict, List, Optional, Tuple

from bench import ratings, version

RESULTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kaggle_task", "results.jsonl")
SCRIPTED = "scripted-bot"       # botbowl's own bot: free, always available, never run on Kaggle itself
# Cheap models from different makers, spread over the site's ratings.
SEEDS = [SCRIPTED, "gpt-6.2-sol", "gemini-3.8-flash", "gpt-6-luna", "claude-haiku-5-5", "gpt-oss-120b"]
OPPONENTS = 5       # as many as the site's placement


def key(model: str) -> str:
    """A model's name in the pool, from any of Kaggle's spellings: anthropic/claude-opus-5@default -> claude-opus-5."""
    return re.sub(r"[@-]default$", "", model.split("/")[-1])


def load(path: str = RESULTS, turns_per_half: Optional[int] = None) -> List[dict]:
    """The stored games that can be rated together: this protocol, and games of the given length."""
    if not os.path.exists(path):
        return []
    with open(path) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    return [r for r in rows if r["protocol"] == version.PROTOCOL_VERSION
            and turns_per_half in (None, r["turns_per_half"])]


def opponents(model: str, results: List[dict], available=None) -> List[str]:
    """Who ``model`` plays. ``available`` limits new opponents to the models Kaggle offers."""
    model = key(model)
    offered = None if available is None else {key(m) for m in available} | {SCRIPTED}
    if model in SEEDS:
        return [s for s in SEEDS if s != model]
    # opponents it already has are kept, since the ratings they were picked by move with every game
    chosen = [r["away_model"] if r["home_model"] == model else r["home_model"]
              for r in results if model in (r["home_model"], r["away_model"])]
    chosen = list(dict.fromkeys(chosen))
    rated = ratings.fit_ratings(results)
    ranked = sorted(rated, key=lambda m: -rated[m]["elo"]) + [s for s in SEEDS if s not in rated]
    ranked = [m for m in ranked if m != model and (offered is None or m in offered)]
    for m in ratings.spread(ranked, OPPONENTS) + ranked:
        if len(chosen) >= OPPONENTS:
            break
        if m not in chosen:
            chosen.append(m)
    return chosen


def fixtures(model: str, results: List[dict], available=None) -> List[Tuple[str, str]]:
    """The games a run of ``model`` still has to play, as (opponent, the model's side)."""
    model = key(model)
    played = {(r["home_model"], r["away_model"]) for r in results}
    out = []
    for opponent in opponents(model, results, available):
        for side in ("home", "away"):
            if side == "away" and {model, opponent} <= set(SEEDS) and opponent != SCRIPTED:
                continue    # the other seed's own run plays this one, as its home game
            if ((model, opponent) if side == "home" else (opponent, model)) not in played:
                out.append((opponent, side))
    return out


def seed(a: str, b: str) -> int:
    """The dice seed of a pairing: the same at home and away, different from pairing to pairing."""
    return zlib.crc32(" ".join(sorted((key(a), key(b)))).encode()) % 1_000_000


def rating(model: str, results: List[dict]) -> Tuple[float, float]:
    """The model's rating on the site's Elo scale (1000 is the pool's average), and the half-width of its 95% range."""
    r = ratings.fit_ratings(results)[key(model)]
    return float(r["elo"]), round(1.96 * r["se"], 1)


def row(match: dict) -> dict:
    """What the pool keeps of a game, from its replay's ``match.json``."""
    return {"match_id": match["match_id"], "home_model": key(match["home_model"] or SCRIPTED),
            "away_model": key(match["away_model"] or SCRIPTED),
            **{k: match[k] for k in ("home_score", "away_score", "winner", "seed", "turns_per_half")},
            "protocol": match["meta"]["harness"]["protocol_version"], "git_sha": match["git_sha"],
            "finished_at": round(match["finished_at"]),
            **{f"{s}_cost": round(match[f"{s}_stats"].get("cost") or 0, 4) for s in ("home", "away")}}


def add_replays(folder: str, path: str = RESULTS) -> List[dict]:
    """Add the scorable games found anywhere under ``folder`` to the results file. Returns the new ones."""
    old = []
    if os.path.exists(path):
        with open(path) as f:
            old = [json.loads(line) for line in f if line.strip()]
    known, new = {r["match_id"] for r in old}, []
    for name in sorted(glob.glob(os.path.join(folder, "**", "replays", "*.zip"), recursive=True)):
        with zipfile.ZipFile(name) as z:
            match = json.loads(z.read("match.json"))
        if match["admissible"] and match["match_id"] not in known:
            known.add(match["match_id"])
            new.append(row(match))
    new.sort(key=lambda r: r["finished_at"])
    if new:
        with open(path, "a") as f:
            f.writelines(json.dumps(r) + "\n" for r in new)
    return new


def table(results: List[dict]) -> List[Dict]:
    """Every rated model, best first, with its rating, 95% range and record."""
    fitted, games = ratings.fit_ratings(results), ratings.aggregate(results)
    return [{"model": m, **fitted[m], **{k: games[m][k] for k in ("played", "wins", "draws", "losses")}}
            for m in sorted(fitted, key=lambda m: -fitted[m]["elo"])]


def show(results: List[dict]) -> str:
    return "\n".join(f"{r['model']:32} {r['elo']:7.0f}  ({r['lo']} to {r['hi']})  "
                     f"{r['wins']}-{r['draws']}-{r['losses']}" for r in table(results))


if __name__ == "__main__":
    for folder in sys.argv[1:]:
        print(f"{len(add_replays(folder))} new games from {folder}")
    print(show(load()))
