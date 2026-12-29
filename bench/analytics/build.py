"""Offline single-writer analytics pipeline. Fail closed before publication."""

import datetime
import fcntl
import hashlib
import shutil
import gzip
import zlib
from collections import Counter
from contextlib import closing
from pathlib import Path

import numpy as np
from bench import ratings as official, version
from . import source, store
from .contracts import SIDES, VERSIONS, VIEWS, totals


def digest(value):
    return hashlib.sha256(store.dump(value).encode()).hexdigest()


def revision():
    directory = Path(__file__).parent
    files = sorted(directory.glob("*.py")) + [directory.parent / "ratings.py"]
    return digest([hashlib.sha256(p.read_bytes()).hexdigest() for p in files])


def file_hash(path):
    if not path.is_file():
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inputs(root, games):
    for pool, rows in games.items():
        for m in rows:
            info = dict(
                pool=pool,
                eligible=source.eligible(m),
                protocol=version.match_protocol(m),
                row_sha256=digest(m),
                **{
                    k: m.get(k)
                    for k in (
                        "id",
                        "home_model",
                        "away_model",
                        "home_score",
                        "away_score",
                        "winner",
                        "tournament_id",
                        "seed",
                        "finished_at",
                        "admissible",
                        "status",
                        "turns_per_half",
                    )
                },
            )
            harness = (m.get("meta") or {}).get("harness") or {}
            info.update(prompt=harness.get("prompt_fingerprint"), harness=harness.get("git_sha"))
            if not info["eligible"]:
                info["exclusion"] = m["status"] if m["status"] != "completed" else "protocol_or_length"
            info["hashes"] = [file_hash(p) for p in source.paths(root, m)] if info["eligible"] else []
            yield info


def identify(manifest):
    return digest(
        [manifest, revision(), version.PROTOCOL_VERSION, VERSIONS, np.__version__, 729, 50000, 2000]
    )


def analyse_one(root, m, info):
    from . import football, transcripts

    frames, log, timeline, hashes = source.evidence(root, m)
    if hashes != info["hashes"]:
        raise ValueError("inputs changed during build")
    result = dict(home={}, away={}, drives=[], issues=[], coverage={})
    for kind, data, module, decode in [
        ("frames", frames, football, source.decode),
        ("transcript", log, transcripts, source.records),
    ]:
        if not data:
            result["coverage"][kind] = "missing"
            result["issues"].append(kind + "_missing")
            continue
        try:
            out = module.analyse(decode(data), m)
            if kind == "transcript":
                result["tool_choice_condition"] = out["tool_choice_condition"]
                result["tool_reconciliation"] = out["joins"]["tool_count_reconciliation"]
                result["outcomes"] = {
                    k: v
                    for k, v in out["joins"].items()
                    if k in transcripts.DEFINITIONS and isinstance(v, dict) and "unit" in v
                }
                for side in SIDES:
                    out[side].pop("tool_choice_condition", None)
                    out[side].update(out["counts"][side])
                    if result["tool_reconciliation"][side]["status"] == "partial":
                        out["issues"].append(side + "_tool_count_mismatch")
                        for key in (
                            "executed",
                            "accepted",
                            "valid_tool_rate",
                            "clean_reply_rate",
                            "immediate_recovery",
                            "repeated_error",
                            "unresolved_at_turn_end",
                        ):
                            if out[side][key]["status"] == "ok":
                                out[side][key].update(
                                    status="partial", reason="terminal_tool_count_mismatch"
                                )
            for side in SIDES:
                result[side].update(out[side])
            if kind == "frames":
                result["drives"] = out["drives"]
            result["issues"].extend(out.get("issues", []))
            result["coverage"][kind] = "partial" if out.get("issues") else "ok"
        except (ValueError, EOFError, gzip.BadGzipFile, zlib.error):
            result["coverage"][kind] = "invalid"
            result["issues"].append(kind + "_invalid")
    return result


def materialise(db, pool, view, games, outputs, manifests):
    from . import ratings
    from .dictionary import dictionary

    result = ratings.analyse(games) if games else dict(models=[], comparisons=[], bootstrap={})
    models = result["models"]
    metrics, units = totals(games, outputs)
    expected = official.fit_ratings(games)
    if {r["id"]: r["elo"] for r in models} != {i: r["elo"] for i, r in expected.items()}:
        raise ValueError("rating parity failure")
    store.put(
        db,
        pool,
        view,
        "rankings",
        "",
        dict(
            models=models,
            bootstrap=result["bootstrap"],
            population=result.get("population", {}),
            dictionary=dictionary(units),
        ),
    )
    for r in models:
        conditions = Counter(
            outputs[m["id"]].get("tool_choice_condition", {}).get(s, "unknown")
            for m in games
            for s in SIDES
            if m[s + "_model"] == r["id"]
        )
        store.put(
            db,
            pool,
            view,
            "models",
            r["id"],
            dict(r, metrics=metrics[r["id"]], tool_choice_counts=dict(conditions)),
        )
    for m in games:
        i = m["id"]
        store.put(db, pool, view, "matches", i, dict(outputs[i], manifest=manifests[pool, i]))
    for r in result["comparisons"]:
        store.put(db, pool, view, "compare", store.dump([r["a"], r["b"]]), r)


def build(root, out, resume):
    from . import views

    games = source.rows(root)
    manifest = list(inputs(root, games))
    index = {(r["pool"], r["id"]): r for r in manifest}
    key = identify(manifest)
    if (out / "CURRENT").exists() and store.current(out).stem == key:
        return False
    counts, coverage, view_coverage = {}, {}, {}
    rev = revision()
    with closing(store.open_stage(out, resume)) as db:
        for row in manifest:
            db.execute("INSERT INTO manifest VALUES(?,?,?)", (row["pool"], row["id"], store.dump(row)))
        for pool, all_rows in games.items():
            rows = [m for m in all_rows if source.eligible(m)]
            outputs = {}
            counts[pool] = {}
            counts_by_kind = Counter()
            for m in rows:
                i = m["id"]
                info = index[pool, i]
                fingerprint = digest([rev, info])
                value = store.lookup(db, pool, i, fingerprint)
                if value is None:
                    value = analyse_one(root, m, info)
                    store.save(db, pool, i, fingerprint, value)
                outputs[i] = value
                counts_by_kind.update(k + "/" + s for k, s in value["coverage"].items())
            coverage[pool] = dict(counts_by_kind)
            view_coverage[pool] = {}
            for view in VIEWS if pool == "main" else ["overall"]:
                selected = rows if view == "overall" else views.select(rows, view)
                counts[pool][view] = len(selected)
                view_coverage[pool][view] = dict(
                    Counter(
                        f"{kind}/{status}"
                        for m in selected
                        for kind, status in outputs[m["id"]]["coverage"].items()
                    )
                )
                materialise(db, pool, view, selected, outputs, index)
                print(pool, view, len(selected), flush=True)
        cutoff = max([r["finished_at"] or 0 for r in manifest if r["eligible"]] or [0])
        stamp = datetime.datetime.fromtimestamp(cutoff, datetime.timezone.utc).isoformat()
        provider = views.summary([m for m in games["main"] if source.eligible(m)], "provider_clean")
        store.finish(
            db,
            dict(
                id=key,
                cutoff=stamp,
                protocol=version.PROTOCOL_VERSION,
                versions=VERSIONS,
                provider_counts={k: provider[k] for k in ("missing", "malformed", "interventions")},
                counts=counts,
                coverage=coverage,
                view_coverage=view_coverage,
                code=rev,
                numpy=np.__version__,
                seed=729,
                draws=50000,
                bootstraps=2000,
                exclusions=dict(Counter(r["exclusion"] for r in manifest if not r["eligible"])),
            ),
        )
    return True


def verify(root, out, staged=True):
    with store.reader(out, staged=staged) as db:
        meta = store.metadata(db)
        games = source.rows(root)
        if identify(list(inputs(root, games))) != meta["id"]:
            raise ValueError("source or code changed; resume against a stable cut")
        for pool, rows in games.items():
            valid = [m for m in rows if source.eligible(m)]
            expected = official.fit_ratings(valid)
            stats = official.aggregate(valid)
            models = store.get(db, pool, "overall", "rankings")["models"]
            if len(expected) != len(models) or len(valid) != meta["counts"][pool]["overall"]:
                raise ValueError("population mismatch")
            for m in models:
                key = m["id"]
                if expected[key]["elo"] != m["elo"] or any(
                    stats[key][k] != m[k] for k in ("wins", "draws", "losses")
                ):
                    raise ValueError("fit or record mismatch")
            for kind in ("frames", "transcript"):
                if sum(v for k, v in meta["coverage"][pool].items() if k.startswith(kind + "/")) != len(
                    valid
                ):
                    raise ValueError("incomplete coverage report")
            for view, n in meta["counts"][pool].items():
                q = "SELECT count(*) FROM document WHERE pool=? AND view=? AND kind='matches'"
                if db.execute(q, (pool, view)).fetchone()[0] != n:
                    raise ValueError("missing matches")
        print(store.dump(meta), flush=True)
        return meta


def require_evidence(meta):
    """Never auto-promote a broken reader or empty production mount."""
    if not meta["counts"]["main"]["overall"]:
        raise ValueError("empty league")
    for pool, counts in meta["counts"].items():
        # Pool results may predate uploads. An absent Kaggle ZIP is not a failed league build.
        if pool == "kaggle":
            continue
        coverage = meta["coverage"][pool]
        for kind in ("frames", "transcript"):
            readable = sum(coverage.get(f"{kind}/{s}", 0) for s in ("ok", "partial"))
            if readable < 0.95 * counts["overall"]:
                raise ValueError(f"insufficient {pool} {kind} coverage")


def run(action, root, out, resume):
    out.mkdir(parents=True, exist_ok=True)
    with (out / "writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "verify":
            return verify(root, out, (out / "stage.sqlite").exists())
        if shutil.disk_usage(out).free < 128 * 1024**2:
            raise OSError("analytics build needs more free space")
        changed = build(root, out, resume or action == "refresh")
        if changed and action == "refresh":
            meta = verify(root, out)
            if (root / "bench.db").is_file():
                require_evidence(meta)
            store.publish(out)
