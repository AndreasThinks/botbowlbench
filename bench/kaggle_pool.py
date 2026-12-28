"""
The Kaggle benchmark's rating pool: who a model plays, and the rating it gets.

It works like the site's own ratings. The first models (``SEEDS``) all play each other, home and away. A model added
later plays ``OPPONENTS`` models spread from the top to the bottom of the current ratings, so its cost doesn't grow
with the pool. Ratings are the site's Bradley-Terry fit (bench/ratings.py) over every stored game.

A Kaggle run only sees its own games, so the site keeps them for all: a finished run's replays are uploaded to it
(.github/workflows/kaggle-sync.yml), and the next run reads the results back from ``LIVE``. The first games are also in
``kaggle_task/results.jsonl``. A run plays only the games that aren't stored yet. One that was cut short can therefore
be finished by running it again, and running a model whose games are all there costs nothing and returns its rating in
the current pool.

Kaggle's games never mix with the site's: they are shorter and Kaggle serves the models.
"""
import glob
import hashlib
import json
import os
import re
import sys
import time
import zipfile
import zlib
from typing import Dict, List, Optional, Tuple

from bench import ratings, version

RESULTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kaggle_task", "results.jsonl")
LIVE = os.environ.get("BOTBOWL_POOL_URL", "https://botbowlbench.com/api/kaggle/results")
TASK = "botbowl-bench"
TASKS = (TASK, "bot-bowl-league")   # only these Kaggle tasks' games count (the second is the first name it had)
SCRIPTED = "scripted-bot"       # botbowl's own bot: free, always available, never run on Kaggle itself
# Cheap models from different makers, spread over the site's ratings.
SEEDS = [SCRIPTED, "gpt-6.2-sol", "gemini-3.8-flash", "gpt-6-luna", "claude-haiku-5-5", "gpt-oss-120b"]
OPPONENTS = 5       # as many as the site's placement
ENTRY_OPPONENT_COST = 0.50      # a game, on average, in dollars: an entrant pays for both sides from $10 a day


def key(model: str) -> str:
    """A model's name in the pool, from any of Kaggle's spellings: anthropic/claude-opus-5@default -> claude-opus-5."""
    return re.sub(r"[@-]default$", "", model.split("/")[-1])


def read(path: Optional[str] = None) -> List[dict]:
    """The games in the results file."""
    path = path or RESULTS
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def fetch(url: str = LIVE, tries: int = 5, wait: float = 10.0) -> List[dict]:
    """The games the site has. Raises if it can't be reached: without them a run would pay to play games again."""
    import requests

    for left in reversed(range(tries)):
        try:
            reply = requests.get(url, timeout=30)
            reply.raise_for_status()
            return reply.json()["results"]
        except (requests.RequestException, ValueError, KeyError) as e:
            if not left:
                raise RuntimeError(f"can't read the stored games from {url}: {e}") from e
            time.sleep(wait)


def load(turns_per_half: Optional[int] = None, more=(), path: Optional[str] = None) -> List[dict]:
    """The stored games that can be rated together: this protocol, and games of the given length. ``more`` are games
    from elsewhere (the site) to add to those in the results file."""
    rows = {r["match_id"]: r for r in [*read(path), *more]}
    return [r for r in rows.values() if r["protocol"] == version.PROTOCOL_VERSION
            and turns_per_half in (None, r["turns_per_half"])]


def costs(results: List[dict]) -> Dict[str, float]:
    """What each model's own calls cost in a game, on average."""
    seen: Dict[str, List[float]] = {}
    for r in results:
        for side in ("home", "away"):
            seen.setdefault(r[f"{side}_model"], []).append(r.get(f"{side}_cost") or 0)
    return {m: sum(c) / len(c) for m, c in seen.items()}


def opponents(model: str, results: List[dict], available=None) -> List[str]:
    """Who ``model`` plays. ``available`` limits new opponents to the models Kaggle offers. A community entry (its
    :func:`entry_key` has a +) gets dearer opponents than ENTRY_OPPONENT_COST only if there are too few others."""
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
    dear = []
    if "+" in model:
        cost = costs(results)
        dear = sorted((m for m in ranked if cost.get(m, 0) > ENTRY_OPPONENT_COST), key=lambda m: cost[m])
        ranked = [m for m in ranked if m not in dear]
    for m in ratings.spread(ranked, OPPONENTS) + ranked + dear:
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


def entry_key(model: str, entry: str) -> str:
    """A community entry's name in the pool: the model's, then the entry's, e.g. gemini-3.8-flash+zone-defence. An
    entrant's own model goes by its name on Hugging Face (hf:owner/name@commit), a bot without a model as "bot"."""
    return f"{key(model.split('@')[0] if model.startswith('hf:') else model) or 'bot'}+{entry}"


def seed(a: str, b: str, salt: str = "") -> int:
    """The dice seed of a pairing: the same at home and away, different from pairing to pairing. A community entry's
    games add the salt the site handed its run, so nobody knows them before the run starts. Those seeds are 128 bits
    wide: a bot that plays has time to try every short seed against the rolls it has seen, and would then know the
    coming ones."""
    names = " ".join(sorted((key(a), key(b))))
    if salt:
        return int.from_bytes(hashlib.sha256(f"{names} {salt}".encode()).digest()[:16], "big")
    return zlib.crc32(names.encode()) % 1_000_000


def rating(model: str, results: List[dict]) -> Tuple[float, float]:
    """The model's rating on the site's Elo scale (1000 is the pool's average), and the half-width of its 95% range."""
    r = ratings.fit_ratings(results)[key(model)]
    return float(r["elo"]), round(1.96 * r["se"], 1)


def row(match: dict) -> dict:
    """What the pool keeps of a game, from its replay's ``match.json``. A community entry plays under its entry
    name."""
    names = {s: key(match[f"{s}_model"] or SCRIPTED) for s in ("home", "away")}
    community = match.get("community")
    if community:
        names[community["side"]] = community["key"]
    return {"match_id": match["match_id"], "home_model": names["home"], "away_model": names["away"],
            **{k: match[k] for k in ("home_score", "away_score", "winner", "seed", "turns_per_half")},
            "protocol": match["meta"]["harness"]["protocol_version"], "git_sha": match["git_sha"],
            "finished_at": round(match["finished_at"]),
            **{f"{s}_cost": round(match[f"{s}_stats"].get("cost") or 0, 4) for s in ("home", "away")}}


def add_replays(folder: str, path: Optional[str] = None) -> List[dict]:
    """Add the scorable games found anywhere under ``folder`` to the results file. Returns the new ones."""
    path = path or RESULTS
    known, new = {r["match_id"] for r in read(path)}, []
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
    print(show(load(more=fetch())))
