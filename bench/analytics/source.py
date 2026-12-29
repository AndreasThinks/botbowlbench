"""Read a consistent export or the mounted data directory without initialising the game DB."""

import gzip
import hashlib
import io
import json
import re
import sqlite3
import struct
import zipfile
import zlib
from contextlib import closing
from pathlib import Path

from bench import version


def eligible(m):
    return (
        m["status"] == "completed"
        and version.is_current_protocol(m)
        and (m.get("pool") != "kaggle" or m.get("turns_per_half") == 4)
    )


def rows(path):
    path = Path(path)
    if (path / "bench.db").is_file():
        with closing(
            sqlite3.connect((path / "bench.db").resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            main = [
                dict(r)
                for r in db.execute("""SELECT m.*, h.name home_name, a.name away_name FROM matches m
                LEFT JOIN models h ON h.id=m.home_model LEFT JOIN models a ON a.id=m.away_model
                WHERE m.status IN ('completed','error','archived')""")
            ]
        for m in main:
            for k in ("meta", "home_stats", "away_stats"):
                if m.get(k):
                    m[k] = json.loads(m[k])
            m["admissible"] = {0: False, 1: True}.get(m["admissible"])
        from bench import kaggle_pool

        extra = [json.loads(f.read_bytes()) for f in sorted((path / "kaggle").glob("*.json"))]
        games = kaggle_pool.load(4, more=[r["pool"] for r in extra if "pool" in r])
    else:
        with (path / "matches.jsonl").open() as f:
            main = [json.loads(line) for line in f if line.strip()]
        k = path / "kaggle.json"
        games = json.loads(k.read_bytes())["results"] if k.exists() else []
    result = {"main": main, "kaggle": []}
    for r in games:
        m = dict(
            r,
            id=r["match_id"],
            status="completed",
            admissible=True,
            tournament_id="kaggle",
            meta={"harness": {"protocol_version": r["protocol"], "git_sha": r.get("git_sha")}},
        )
        for s in ("home", "away"):
            m[s + "_name"] = r[s + "_model"]
            m[s + "_stats"] = {"cost": r.get(s + "_cost")}
        result["kaggle"].append(m)
    for pool, games in result.items():
        seen = set()
        for m in games:
            key = m["id"]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,220}", key) or key in seen:
                raise ValueError("Invalid or duplicate match ID")
            seen.add(key)
            m["pool"] = pool
            if pool == "kaggle":
                hydrate(path, m)
        games.sort(key=lambda m: m["id"])
    return result


def hydrate(root, match):
    """Join unrounded spend and instrumentation only to a matching Kaggle result."""
    from bench import kaggle_pool

    archive = paths(root, match)[0]
    if not archive.is_file():
        return
    with zipfile.ZipFile(archive) as z:
        raw = json.loads(z.read("match.json"))
    summary = kaggle_pool.row(raw)
    if any(match.get(k) != v for k, v in summary.items()):
        raise ValueError("Kaggle archive and result differ: " + match["id"])
    for field in ("home_stats", "away_stats", "meta", "frames"):
        if field in raw:
            match[field] = raw[field]


def decode(data):
    offset = 0
    while offset < len(data):
        if len(data) - offset < 4:
            raise ValueError("partial frame header")
        (size,) = struct.unpack_from("<I", data, offset)
        offset += 4
        if not size or offset + size > len(data):
            raise ValueError("partial frame")
        yield json.loads(zlib.decompress(data[offset : offset + size]))
        offset += size


def records(data):
    stream = io.BytesIO(data)
    if data.startswith(b"\x1f\x8b"):
        stream = gzip.GzipFile(fileobj=stream)
    for line in stream:
        if line.strip():
            yield json.loads(line)


def paths(root, m):
    key = m["id"]
    if m["pool"] == "kaggle":
        return [root / "kaggle" / (key + ".zip")]
    return [
        root / "frames" / (key + ".frames"),
        root / "transcripts" / (key + ".jsonl.gz"),
        root / "frames" / (key + ".timeline.json"),
    ]


def evidence(root, m):
    files = paths(root, m)
    data = [p.read_bytes() if p.is_file() else None for p in files]
    hashes = [hashlib.sha256(b).hexdigest() if b is not None else None for b in data]
    if len(data) == 1:
        if not data[0]:
            return None, None, None, hashes
        with zipfile.ZipFile(io.BytesIO(data[0])) as z:
            if json.loads(z.read("match.json"))["match_id"] != m["id"]:
                raise ValueError("wrong replay")
            data = [
                z.read(n) if n in z.namelist() else None
                for n in ("frames.bin", "transcript.jsonl.gz", "timeline.json")
            ]
    return (*data, hashes)
