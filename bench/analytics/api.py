"""Snapshot-only reads. No access to match archives, model APIs or the scheduler."""

import json
import os
import sqlite3
from contextlib import ExitStack
from pathlib import Path

from flask import Response, abort, jsonify, render_template, request

from . import store
from .contracts import VIEWS


def export_rows(db, pool, view, table):
    if table in ("models", "dictionary"):
        rankings = store.get(db, pool, view, "rankings")
        if table == "models":
            for model in rankings["models"]:
                yield store.get(db, pool, view, "models", model["id"])
        else:
            for key, spec in rankings["dictionary"].items():
                yield dict(spec, metric_id=key)
        return
    query = "SELECT id,body FROM document WHERE pool=? AND view=? AND kind='matches' ORDER BY id"
    for key, raw in db.execute(query, (pool, view)):
        m = json.loads(raw)
        if table == "manifest":
            yield m["manifest"]
        elif table == "drives":
            for d in m["drives"]:
                yield dict(d, match_id=key)
        else:
            for side in ("home", "away"):
                for name, metric in m[side].items():
                    yield dict(metric, match_id=key, side=side, metric_id=name)


def stale(out):
    try:
        status = json.loads((out / "status.json").read_bytes())
        return not isinstance(status, dict) or status.get("stale") is not False
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True


def install(app):
    out = Path(os.environ["ANALYTICS_DIR"])

    @app.context_processor
    def available():
        return {"analytics_enabled": (out / "CURRENT").is_file()}

    @app.get("/compare")
    def analytics_compare():
        return render_template("compare.html", page="compare")

    @app.get("/api/analytics/v1/<kind>")
    @app.get("/api/analytics/v1/<kind>/<key>")
    def analytics(kind, key=""):
        pool = request.args.get("pool", "main")
        view = request.args.get("view", "overall")
        if (
            pool not in ("main", "kaggle")
            or view not in VIEWS
            or (pool == "kaggle" and view != "overall")
        ):
            abort(400)
        if kind not in ("manifest", "rankings", "models", "matches", "compare", "export"):
            abort(404)
        try:
            with ExitStack() as stack:
                db = stack.enter_context(store.reader(out))
                meta = store.metadata(db)
                if request.args.get("snapshot", meta["id"]) != meta["id"]:
                    return jsonify(error="Snapshot changed; reload the comparison."), 409
                counts = meta["counts"][pool]
                header = dict(
                    snapshot=meta["id"],
                    cutoff=meta["cutoff"],
                    pool=pool,
                    view=view,
                    stale=stale(out),
                    versions=meta["versions"],
                    protocol=meta["protocol"],
                    games=counts[view],
                    coverage=meta.get("view_coverage", {})
                    .get(pool, {})
                    .get(view, meta.get("coverage", {}).get(pool, {}) if view == "overall" else {}),
                    total=counts["overall"],
                    excluded=counts["overall"] - counts[view],
                )
                if kind == "export":
                    if key not in (
                        "models.jsonl",
                        "metrics.jsonl",
                        "manifest.jsonl",
                        "drives.jsonl",
                        "dictionary.jsonl",
                    ):
                        abort(404)
                    table = key.split(".")[0]
                    rows = export_rows(db, pool, view, table)
                    content = (store.dump(dict(header, data=r)) + "\n" for r in rows)
                    response = Response(
                        content,
                        mimetype="application/x-ndjson",
                        headers={
                            "Content-Disposition": f"attachment; filename={pool}-{view}-{key}",
                            "X-Analytics-Snapshot": meta["id"],
                        },
                    )
                    # Keep the original inode open until WSGI closes this response.
                    response.call_on_close(stack.pop_all().close)
                    return response
                if kind == "compare":
                    a, b = (request.args.get(k) for k in ("a", "b"))
                    if not a or not b or a == b or key:
                        abort(400)
                    key = store.dump([a, b])
                data = meta if kind == "manifest" and not key else store.get(db, pool, view, kind, key)
                if data is None:
                    abort(404)
                if kind == "compare":
                    for field, side in [("left", a), ("right", b)]:
                        data[field] = store.get(db, pool, view, "models", side)
                if kind in ("matches", "models", "compare"):
                    specs = store.get(db, pool, view, "rankings")["dictionary"]
                    for dest in [data["left"], data["right"]] if kind == "compare" else [data]:
                        dest["dictionary"] = specs
                result = jsonify(**header, data=data)
                result.cache_control.no_cache = True
                result.add_etag()
                return result.make_conditional(request)
        except (OSError, ValueError, sqlite3.Error):
            return jsonify(error="Analytics snapshot unavailable"), 503
