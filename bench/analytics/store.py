"""Immutable analytics generations; the only mutable pointer is CURRENT."""

import json
import os
import re
import shutil
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


def dump(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":"))


def current(out):
    key = (out / "CURRENT").read_text().strip()
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("bad generation")
    return out / (key + ".sqlite")


@contextmanager
def reader(out, *, staged=False):
    path = out / "stage.sqlite" if staged else current(out)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        yield db


def open_stage(out, resume):
    out.mkdir(exist_ok=True, parents=True)
    path = out / "stage.sqlite"
    if path.exists() and not resume:
        raise FileExistsError("Existing stage: use --resume or a fresh directory")
    if not path.exists() and (out / "CURRENT").exists():
        shutil.copyfile(current(out), out / "stage.tmp")
        os.replace(out / "stage.tmp", path)
    db = sqlite3.connect(path)
    db.executescript("""
      CREATE TABLE IF NOT EXISTS evidence(pool TEXT, id TEXT, hash TEXT, body TEXT, PRIMARY KEY(pool,id));
      CREATE TABLE IF NOT EXISTS manifest(pool TEXT, id TEXT, body TEXT, PRIMARY KEY(pool,id));
      CREATE TABLE IF NOT EXISTS document(pool TEXT, view TEXT, kind TEXT, id TEXT, body TEXT,
                                          PRIMARY KEY(pool,view,kind,id));
      CREATE TABLE IF NOT EXISTS generation(body TEXT);
      DELETE FROM generation;
      DELETE FROM document;
      DELETE FROM manifest;
    """)
    return db


def lookup(db, pool, key, digest):
    row = db.execute(
        "SELECT body FROM evidence WHERE pool=? AND id=? AND hash=?", (pool, key, digest)
    ).fetchone()
    return json.loads(row[0]) if row else None


def save(db, pool, key, digest, output):
    with db:
        db.execute("INSERT OR REPLACE INTO evidence VALUES(?,?,?,?)", (pool, key, digest, dump(output)))


def put(db, pool, view, kind, key, value):
    db.execute("INSERT INTO document VALUES(?,?,?,?,?)", (pool, view, kind, key, dump(value)))


def get(db, pool, view, kind, key=""):
    row = db.execute(
        "SELECT body FROM document WHERE pool=? AND view=? AND kind=? AND id=?", (pool, view, kind, key)
    ).fetchone()
    return json.loads(row[0]) if row else None


def finish(db, manifest):
    with db:
        db.execute(
            "DELETE FROM evidence WHERE NOT EXISTS (SELECT 1 FROM manifest m WHERE m.pool=evidence.pool "
            "AND m.id=evidence.id)"
        )
        db.execute("INSERT INTO generation VALUES(?)", (dump(manifest),))


def metadata(db):
    row = db.execute("SELECT body FROM generation").fetchone()
    if not row:
        raise ValueError("incomplete generation")
    return json.loads(row[0])


def point(out, key):
    if not re.fullmatch("[0-9a-f]{64}", key) or not (out / (key + ".sqlite")).is_file():
        raise ValueError("missing generation")
    (out / "NEXT").write_text(key)
    os.replace(out / "NEXT", out / "CURRENT")


def publish(out):
    with reader(out, staged=True) as db:
        key = metadata(db)["id"]
        if not re.fullmatch("[0-9a-f]{64}", key) or db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("invalid snapshot")
    old = current(out) if (out / "CURRENT").exists() else None
    os.replace(out / "stage.sqlite", out / (key + ".sqlite"))
    point(out, key)
    for f in out.glob("*.sqlite"):
        if re.fullmatch("[0-9a-f]{64}", f.stem) and f != old and f.stem != key:
            f.unlink()
