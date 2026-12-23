"""
Games played in Kaggle benchmark runs, imported from their replay zips, for the site's "Kaggle" section.

A Kaggle run saves one zip per game (``save_replay`` in bench/kaggle.py, described in kaggle_task/README.md):
``match.json`` (scores, stats, meta, names, scored_side, house_model...), ``frames.bin`` (the site's .frames
format), ``timeline.json``, ``events.jsonl`` and ``transcript.jsonl.gz``.

These games live apart from the site's own: files under ``<data dir>/kaggle/`` and nothing in the database, so
they never reach ratings, the leaderboard, the match archive or the dataset export. Each import keeps the zip as
uploaded (``<id>.zip``) and a summary next to it (``<id>.json``) for the list page.
"""
import io
import json
import os
import re
import struct
import threading
import time
import zipfile
from typing import Dict, List, Optional

from bench import config, kaggle_pool

REPLAY_FORMAT = 1
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")
MAX_BYTES = 64 * 1024 * 1024

_lock = threading.Lock()
_cache: Dict[str, dict] = {}   # id -> {"match", "timeline", "events", "frames"}


class ReplayError(ValueError):
    """The upload isn't a Kaggle replay this version of the site can show."""


def root() -> str:
    d = os.path.join(config.data_dir(), "kaggle")
    os.makedirs(d, exist_ok=True)
    return d


def _path(gid: str, ext: str) -> str:
    if not ID_RE.match(gid or ""):
        raise KeyError(gid)
    return os.path.join(root(), f"{gid}.{ext}")


def zip_path(gid: str) -> str:
    return _path(gid, "zip")


def unpack_frames(data: bytes) -> List[bytes]:
    frames, i = [], 0
    while i + 4 <= len(data):
        (n,) = struct.unpack_from("<I", data, i)
        frames.append(data[i + 4:i + 4 + n])
        i += 4 + n
    return frames


def _read(data: bytes) -> dict:
    """The parts of a replay zip, checked. Raises :class:`ReplayError`."""
    if len(data) > MAX_BYTES:
        raise ReplayError(f"file is over {MAX_BYTES // 2**20} MB")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = set(z.namelist())
        if sum(i.file_size for i in z.infolist()) > 4 * MAX_BYTES:
            raise ReplayError("the replay unpacks to more than it should")
        missing = {"match.json", "frames.bin", "timeline.json", "events.jsonl"} - names
        if missing:
            raise ReplayError(f"not a Kaggle replay: {', '.join(sorted(missing))} missing")
        match = json.loads(z.read("match.json"))
        timeline = json.loads(z.read("timeline.json"))
        events = [json.loads(line) for line in z.read("events.jsonl").decode("utf-8").splitlines() if line.strip()]
        frames = unpack_frames(z.read("frames.bin"))
        has_transcript = "transcript.jsonl.gz" in names
    except ReplayError:
        raise
    except (zipfile.BadZipFile, ValueError, KeyError, UnicodeDecodeError) as e:
        raise ReplayError(f"not a readable replay zip: {e}")
    if not isinstance(match, dict) or match.get("source") != "kaggle":
        raise ReplayError("match.json is not from a Kaggle run (source must be 'kaggle')")
    if match.get("format") != REPLAY_FORMAT:
        raise ReplayError(f"replay format {match.get('format')} (this site reads format {REPLAY_FORMAT})")
    if not ID_RE.match(str(match.get("match_id") or "")):
        raise ReplayError("match_id is missing or has characters other than letters, digits, '.', '_' and '-'")
    if not frames:
        raise ReplayError("the replay has no frames")
    if not isinstance(timeline, list) or len(timeline) != len(frames):
        raise ReplayError(f"{len(frames)} frames but {len(timeline) if isinstance(timeline, list) else 'no'} "
                          f"timeline points")
    for i, e in enumerate(events):   # the site's events API numbers events; the file keeps their order
        e["id"] = i + 1
    return {"match": match, "timeline": timeline, "events": events, "frames": frames,
            "has_transcript": has_transcript}


SCRIPTED_NAME = "Bot Bowl scripted bot"


def pool_key(model: Optional[str]) -> str:
    """A model's name in the Kaggle rating pool (bench/kaggle_pool.py key(); None is the scripted bot)."""
    if not model:
        return "scripted-bot"
    return re.sub(r"[@-]default$", "", model.split("/")[-1])


def summary(r: dict, extra: Optional[dict] = None) -> dict:
    """What the Kaggle page lists for a game. Both seats are benchmarked models: a game counts for both."""
    m = r["match"]

    def cost(s):
        return round(float((m.get(f"{s}_stats") or {}).get("cost") or 0), 4)

    def name(s):
        return m.get(f"{s}_name") or (SCRIPTED_NAME if not m.get(f"{s}_model") else s.title())

    return {"id": m["match_id"], "home_name": name("home"), "away_name": name("away"),
            "home_model": m.get("home_model"), "away_model": m.get("away_model"),
            "home_key": pool_key(m.get("home_model")), "away_key": pool_key(m.get("away_model")),
            "home_score": m.get("home_score"), "away_score": m.get("away_score"), "winner": m.get("winner"),
            "duration": m.get("duration"), "started_at": m.get("started_at"), "finished_at": m.get("finished_at"),
            "frames": len(r["frames"]), "admissible": bool(m.get("admissible")), "error": m.get("error"),
            "seed": m.get("seed"), "turns_per_half": m.get("turns_per_half"), "git_sha": m.get("git_sha"),
            # the seat of the model whose Kaggle run played the game
            "side": m.get("scored_side") if m.get("scored_side") in ("home", "away") else None,
            "home_cost": cost("home"), "away_cost": cost("away"),
            "has_transcript": r["has_transcript"], "imported_at": round(time.time(), 3),
            **(extra or {})}


def import_replay(data: bytes, extra: Optional[dict] = None) -> dict:
    """Check and store one replay zip. ``extra`` (e.g. the Kaggle task and run) is kept with its summary.
    Importing the same match id again replaces it."""
    r = _read(data)
    gid = r["match"]["match_id"]
    s = summary(r, extra)
    if s["admissible"] and (s.get("task") in kaggle_pool.TASKS or s.get("community")):
        try:
            # a community entry's game (bench/community.py) is rated apart from the league, never in it
            s["community_pool" if s.get("community") else "pool"] = kaggle_pool.row(r["match"])
        except (KeyError, TypeError) as e:
            raise ReplayError(f"match.json lacks what the ratings need: {e!r}")
    with _lock:
        for path, body in ((zip_path(gid), data), (_path(gid, "json"), json.dumps(s).encode("utf-8"))):
            with open(path + ".tmp", "wb") as f:
                f.write(body)
            os.replace(path + ".tmp", path)
        _cache.pop(gid, None)
    return s


def delete(gid: str) -> bool:
    found = False
    with _lock:
        for ext in ("zip", "json"):
            path = _path(gid, ext)
            if os.path.exists(path):
                os.remove(path)
                found = True
        _cache.pop(gid, None)
    return found


def list_games() -> List[dict]:
    out = []
    for name in os.listdir(root()):
        if name.endswith(".json"):
            try:
                with open(os.path.join(root(), name)) as f:
                    out.append(json.load(f))
            except (OSError, ValueError):
                continue
    out.sort(key=lambda g: g.get("finished_at") or g.get("imported_at") or 0, reverse=True)
    return out


def results() -> List[dict]:
    """Every game that counts for the Kaggle ratings: the repository's results file plus the league games imported."""
    return kaggle_pool.load(more=[g["pool"] for g in list_games() if "pool" in g])


def get_summary(gid: str) -> Optional[dict]:
    try:
        with open(_path(gid, "json")) as f:
            return json.load(f)
    except (KeyError, OSError, ValueError):
        return None


def load(gid: str) -> Optional[dict]:
    """A stored game: {"match", "timeline", "events", "frames" (zlib blobs), "has_transcript"}, or None."""
    with _lock:
        if gid in _cache:
            return _cache[gid]
    try:
        with open(zip_path(gid), "rb") as f:
            r = _read(f.read())
    except (KeyError, OSError, ReplayError):
        return None
    with _lock:
        if len(_cache) >= 6:
            _cache.pop(next(iter(_cache)))
        _cache[gid] = r
    return r


def transcript(gid: str) -> Optional[bytes]:
    try:
        with zipfile.ZipFile(zip_path(gid)) as z:
            return z.read("transcript.jsonl.gz")
    except (KeyError, OSError, zipfile.BadZipFile):
        return None
