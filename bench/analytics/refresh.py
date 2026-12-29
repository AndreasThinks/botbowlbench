"""Idle-only, low-priority production refresh coordinator."""

import fcntl
import hashlib
from contextlib import closing
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path


def fingerprint(source):
    """Cheap input identity: completion rows plus evidence file size/mtime."""
    source = Path(source)
    rows = []
    matches = source / "matches.jsonl"
    if matches.is_file():
        for line in matches.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get("status") == "completed":
                    rows.append((row.get("id"), row.get("finished_at"), row.get("status")))
    dbfile = source / "bench.db"
    if dbfile.is_file():
        uri = dbfile.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            rows = db.execute(
                "SELECT * FROM matches WHERE status IN ('completed','archived','error') ORDER BY id"
            ).fetchall()
            rows.extend(db.execute("SELECT id,name FROM models ORDER BY id"))
    files = []
    for directory in ("frames", "transcripts", "kaggle"):
        root = source / directory
        if root.exists():
            for p in sorted(root.rglob("*")):
                if p.is_file():
                    st = p.stat()
                    files.append(
                        (
                            str(p.relative_to(source)),
                            st.st_size,
                            st.st_mtime_ns,
                            st.st_ctime_ns,
                            st.st_ino,
                        )
                    )
    for name in ("matches.jsonl", "kaggle.json"):
        p = source / name
        if p.is_file():
            st = p.stat()
            files.append((name, st.st_size, st.st_mtime_ns))
    digest = hashlib.sha256(json.dumps([rows, files], separators=(",", ":")).encode())
    directory = Path(__file__).parent
    for path in sorted(directory.glob("*.py")) + [
        directory.parent / "ratings.py",
        directory.parent / "version.py",
        directory.parents[1] / "kaggle_task/results.jsonl",
    ]:
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


def idle(source):
    """Do not refresh while any match is active in the primary database."""
    dbfile = Path(source) / "bench.db"
    if not dbfile.is_file():
        export = Path(source) / "matches.jsonl"
        if not export.is_file():
            return True
        return not any(
            json.loads(line).get("status") in ("running", "queued", "pending")
            for line in export.read_text().splitlines()
            if line.strip()
        )
    with closing(sqlite3.connect(dbfile.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        # Queued fixtures on an active hold cannot start. A hold never stops a live game.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='health_holds'").fetchone():
            return (
                db.execute("""
                SELECT 1 FROM matches m WHERE m.status IN ('running','pending')
                OR (m.status='queued' AND NOT EXISTS (
                    SELECT 1 FROM health_holds h WHERE h.status='active'
                    AND h.model_id IN (m.home_model, m.away_model)
                )) LIMIT 1
            """).fetchone()
                is None
            )
        return (
            db.execute(
                "SELECT 1 FROM matches WHERE status IN ('running','queued','pending') LIMIT 1"
            ).fetchone()
            is None
        )


def write_status(
    out, *, stale, cutoff=None, duration=0, free_bytes=None, now=None, fingerprint=None, error=None
):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    now = time.time() if now is None else now
    lag = None if cutoff is None else max(0, int(now - cutoff))
    value = {
        "stale": bool(stale),
        "cutoff": cutoff,
        "lag_seconds": lag,
        "duration_seconds": round(float(duration), 3),
        "free_bytes": free_bytes,
        "fingerprint": fingerprint,
    }
    # Deliberately omit exception text: it can contain paths or environment data.
    tmp = out / "status.tmp"
    tmp.write_text(json.dumps(value, sort_keys=True, allow_nan=False) + "\n")
    os.replace(tmp, out / "status.json")
    return value


def launch(source, out, timeout=6 * 60 * 60):
    """Build in a child with only non-secret runtime variables inherited."""
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL") if k in os.environ}
    env.update(
        PYTHONDONTWRITEBYTECODE="1", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1"
    )
    cmd = [
        "nice",
        "-n",
        "10",
        sys.executable,
        "-m",
        "bench.analytics",
        "refresh",
        "--source",
        str(source),
        "--out",
        str(out),
    ]
    return subprocess.run(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        cwd=Path(__file__).resolve().parents[2],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        check=False,
    ).returncode


def start_background(interval=300):
    """Start a daemon refresh loop; the child build remains isolated."""
    import threading

    source = Path(os.environ.get("DATA_DIR", "/data")).resolve()
    out = Path(os.environ["ANALYTICS_DIR"]).resolve()
    from .__main__ import allowed

    if not allowed(source, out, "refresh"):
        return None

    def loop():
        while True:
            try:
                if (source / "bench.db").is_file():
                    result = run(source, out)
                    if not result["skipped"]:
                        print("Analytics refresh:", result, flush=True)
            except Exception as exc:
                print("Analytics refresh failed:", type(exc).__name__, flush=True)
            time.sleep(interval)

    thread = threading.Thread(target=loop, name="analytics-refresh", daemon=True)
    thread.start()
    return thread


def cutoff(out):
    from . import store

    with store.reader(out) as db:
        import datetime

        value = store.metadata(db).get("cutoff")
        return datetime.datetime.fromisoformat(value).timestamp() if value else None


def run(source, out):
    source, out = Path(source), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    lockpath = out / "refresh.lock"
    with lockpath.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"skipped": True, "reason": "refresh already running"}
        if not idle(source):
            return {"skipped": True, "reason": "matches active"}
        current = out / "CURRENT"
        previous = None
        try:
            if current.is_file():
                previous = cutoff(out)
        except (OSError, ValueError, sqlite3.Error):
            previous = None
        key = fingerprint(source)
        status_path = out / "status.json"
        try:
            status = json.loads(status_path.read_text())
        except (OSError, ValueError):
            status = {}
        if previous is not None and status.get("fingerprint") == key and status.get("stale") is False:
            return {"skipped": True, "reason": "unchanged", "fingerprint": key}
        started = time.time()
        code = -1
        try:
            code = launch(source, out)
        except (OSError, subprocess.TimeoutExpired):
            code = -1
        elapsed = time.time() - started
        try:
            latest = cutoff(out) if current.is_file() else None
        except (OSError, ValueError, sqlite3.Error):
            latest = None
        if latest is None:
            code = -1
        free = shutil.disk_usage(out).free
        if code == 0:
            write_status(out, stale=False, cutoff=latest, duration=elapsed, free_bytes=free, fingerprint=key)
        else:
            write_status(
                out,
                stale=True,
                cutoff=previous,
                duration=elapsed,
                free_bytes=free,
                fingerprint=status.get("fingerprint"),
            )
        return {"skipped": False, "stale": code != 0, "duration_seconds": round(elapsed, 3)}
