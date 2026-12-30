"""
Web server: the benchmark site (live games, leaderboard, tournaments, model profiles) and its native replay renderer.
"""
import gzip
import hmac
import json
import os
import threading
import time

from flask import (Flask, Response, abort, jsonify, render_template, request, send_file, send_from_directory,
                   stream_with_context)

from bench import community, config, db, export, kaggle_pool, kaggle_store, model_info, ratings, repairs, version
from bench import health as tripwire
from bench.link_cards import LinkCards, jpeg
from bench.scheduler import get_bench
from bench.storage import frame_json, load_frames, load_timeline
from bench.transcript import transcript_path

BENCH_STATIC = os.path.join(os.path.dirname(__file__), "static")


def create_app(start_scheduler: bool = True) -> Flask:
    app = Flask(__name__,
                static_folder=None,
                template_folder=os.path.join(os.path.dirname(__file__), "templates"))
    bench = get_bench()
    bench.sync_models(force=True)
    checker = community.Checker()
    if start_scheduler:
        bench.start()
        checker.start()
        threading.Thread(target=model_info.catalog, daemon=True).start()  # warm the OpenRouter descriptions

    # ---- helpers -------------------------------------------------------------------------------
    def models_by_id():
        return {m["id"]: m for m in db.rows("SELECT id, name, provider, model, enabled, added_at FROM models")}

    def name_of(names, model_id):
        return names.get(model_id, {}).get("name", model_id)

    def match_summary(m, names):
        m = dict(m)
        for k in ("home_stats", "away_stats"):
            m.pop(k, None)
        m["home_name"], m["away_name"] = name_of(names, m["home_model"]), name_of(names, m["away_model"])
        return m

    def live_fields(runner):
        """Score and clock of a running game, plus which model's reply the game is waiting on and since when."""
        g = runner.session.game
        waiting = {side: d.waiting for side, d in runner.drivers.items() if d.waiting}
        return {"home_score": g.state.home_team.state.score, "away_score": g.state.away_team.state.score,
                "half": g.state.half, "turn": max(g.state.home_team.state.turn, g.state.away_team.state.turn),
                "waiting": waiting, "server_time": time.time()}

    def placement_links(tid):
        """match id -> {model: role} for the games of a placement (a shared game counts for several newcomers)."""
        out = {}
        for r in db.rows("SELECT f.match_id, f.model_id, f.role FROM placement_fixtures f JOIN matches m "
                         "ON m.id=f.match_id WHERE m.tournament_id=?", (tid,)):
            out.setdefault(r["match_id"], {})[r["model_id"]] = r["role"]
        return out

    def with_links(m, names, links, held=()):
        """A match summary with whether it is a top-up, which newcomers it counts for and whether it waits on a
        health hold."""
        who = links.get(m["id"], {})
        return {**match_summary(m, names), "top_up": "top_up" in who.values(),
                "for_models": list(who), "for_names": [name_of(names, x) for x in who],
                "held": m["home_model"] in held or m["away_model"] in held}

    def tbc_rows(t, names):
        """Stand in for a placement's top-up games, which aren't scheduled until a newcomer's queued games are done:
        one row per newcomer, with how many it may still add."""
        return [{"tbc": True, "tournament_id": t["id"], "games": n, "home_model": model,
                 "home_name": name_of(names, model)}
                for model, n in bench.member_top_ups(t).items()]

    def upcoming(names, limit=12):
        """The next queued games in play order, with top-ups marked, plus a row for top-ups not yet scheduled."""
        out = []
        held = bench.held_models()
        for t in db.rows("SELECT * FROM tournaments WHERE status IN ('queued','running') ORDER BY created_at, id"):
            if len(out) >= limit:
                break
            rows = db.rows("SELECT * FROM matches WHERE tournament_id=? AND status='queued' ORDER BY seq",
                           (t["id"],))
            links = placement_links(t["id"]) if t["kind"] == "placement" else {}
            for m in rows[:limit - len(out)]:
                out.append(with_links(m, names, links, held))
            if not rows or out[-1]["id"] == rows[-1]["id"]:
                out.extend(tbc_rows(t, names))
        return out

    def completed_matches(where="", args=()):
        """Completed games for rankings, oldest first: current protocol only (archives keep the rest)."""
        ms = db.rows(f"SELECT * FROM matches WHERE status='completed' {where} ORDER BY finished_at", args)
        return [m for m in map(db.decode_match, ms) if version.is_current_protocol(m)]

    _derived = {}

    def per_results(name, compute):
        """``compute()``, worked out again only once the set of completed games has changed (one finished, or was
        archived or requeued)."""
        sig = db.row("SELECT COUNT(*) AS n, MAX(finished_at) AS t FROM matches WHERE status='completed'")
        hit = _derived.get(name)
        if hit is None or hit[0] != (sig["n"], sig["t"]):
            hit = _derived[name] = ((sig["n"], sig["t"]), compute())
        return hit[1]

    def rankings():
        """Rating fit (with its history) and per-model aggregates over the current protocol's games."""
        def compute():
            ms = completed_matches()
            return {"elo": ratings.compute_elo(ms), "agg": ratings.aggregate(ms), "matches": len(ms)}
        return per_results("rankings", compute)

    def leaders():
        """tournament id -> the model on top of its table."""
        def compute():
            by_tournament = {}
            for m in completed_matches():
                by_tournament.setdefault(m["tournament_id"], []).append(m)
            return {tid: ratings.standings(ms)[0]["model"] for tid, ms in by_tournament.items()}
        return per_results("leaders", compute)

    def recent_events(model_id, kind, limit):
        """A model's latest events of one kind across its games, newest first, as (payload, match id, opponent id)."""
        return [(json.loads(e["payload"]), e["match_id"], e["away_model"] if e["side"] == "home" else e["home_model"])
                for e in db.rows(
                    "SELECT e.payload, e.side, m.home_model, m.away_model, m.id AS match_id FROM events e "
                    "JOIN matches m ON m.id=e.match_id WHERE e.kind=? AND "
                    "((e.side='home' AND m.home_model=?) OR (e.side='away' AND m.away_model=?)) "
                    "ORDER BY e.id DESC LIMIT ?", (kind, model_id, model_id, limit))]

    _health_cache = {}

    def all_health(names=None):
        """Tripwire signals of every condition, recomputed only when a game finishes or a hold changes. Reads the
        stored per-game records only: no transcripts, no network."""
        names = names or models_by_id()
        holds = bench.held_models()
        sig = db.row("SELECT COUNT(*) AS n, MAX(finished_at) AS t FROM matches WHERE status='completed'")
        key = (sig["n"], sig["t"], tuple(sorted((k, h["id"]) for k, h in holds.items())), tuple(sorted(names)))
        if _health_cache.get("key") != key:
            by = {mid: [] for mid in names}
            for m in db.rows("SELECT id, home_model, away_model, home_stats, away_stats, meta, finished_at "
                             "FROM matches WHERE status='completed'"):
                m = db.decode_match(m)
                for mid in (m["home_model"], m["away_model"]):
                    if mid in by:
                        by[mid].append(m)
            data = {mid: bench.condition_health(mid, by[mid], holds) for mid in names}
            _health_cache.update(key=key, data=data)
        return _health_cache["data"]

    def setup_of(model_id):
        """The request setup of one condition against the house request (config.request_setup); None for a baseline."""
        return config.request_setup(bench.models.get(model_id) or bench._model_cfg(model_id), bench.settings)

    def inference_exceptions():
        """LLM conditions whose request differs from the house default, with their written reason, for the About
        page."""
        out = []
        for m in bench.models.values():
            setup = config.request_setup(m, bench.settings)
            if setup and not setup["default"]:
                out.append({"id": m["id"], "name": m["name"], "enabled": bool(m.get("enabled", True)),
                            "notes": [f"{p['label'].lower()} {p['value']}" for p in setup["parts"] if p["differs"]],
                            "reason": setup["reason"]})
        return out

    def require_admin():
        token = os.environ.get("ADMIN_TOKEN")
        given = request.headers.get("Authorization", "").replace("Bearer ", "") or request.args.get("token", "")
        if not token or not hmac.compare_digest(token, given):
            abort(403)

    # ---- pages ---------------------------------------------------------------------------------
    cards = LinkCards(bench, rankings)

    @app.route("/")
    def home():
        live = db.row("SELECT id FROM matches WHERE status='running' ORDER BY started_at DESC LIMIT 1")
        return render_template("home.html", page="home", card=cards.metadata(live and live["id"], "/"))

    @app.route("/preview/site.jpg")
    def site_card():
        return Response(jpeg('{"kind":"site"}', ()), mimetype="image/jpeg",
                        headers={"Cache-Control": "public, max-age=3600"})

    @app.route("/preview/<match_id>/<key>.jpg")
    def match_card(match_id, key):
        if len(key) != 20 or any(c not in "0123456789abcdef" for c in key):
            abort(404)
        image, exact = cards.image(match_id, key)
        if not image:
            abort(404)
        return Response(image, mimetype="image/jpeg",
                        headers={"Cache-Control": "public, max-age=86400" if exact else "no-store"})

    @app.route("/leaderboard")
    def leaderboard_page():
        return render_template("leaderboard.html", page="leaderboard")

    @app.route("/tournaments")
    def tournaments_page():
        return render_template("tournaments.html", page="tournaments")

    @app.route("/tournaments/<int:tid>")
    def tournament_page(tid):
        return render_template("tournament.html", page="tournaments", tid=tid)

    @app.route("/match/<match_id>")
    def match_page(match_id):
        card = cards.metadata(match_id, request.path)
        if card is None:
            abort(404)
        return render_template("match.html", page="match", match_id=match_id, card=card)

    @app.route("/models/<model_id>")
    def model_page(model_id):
        if db.row("SELECT id FROM models WHERE id=?", (model_id,)) is None:
            abort(404)
        return render_template("model.html", page="leaderboard", model_id=model_id)

    @app.route("/about")
    def about_page():
        return render_template("about.html", page="about", settings=bench.settings, protocol=version.PROTOCOL_VERSION)

    @app.route("/methodology")
    def methodology_page():
        s = bench.settings
        return render_template("methodology.html", page="about", settings=s, defaults=config.DEFAULT_SETTINGS,
                               thresholds=tripwire.THRESHOLDS, signals=tripwire.SIGNALS,
                               health_version=tripwire.HEALTH_VERSION, protocol=version.PROTOCOL_VERSION,
                               exceptions=inference_exceptions())

    @app.route("/matches")
    def matches_page():
        return render_template("matches.html", page="matches")

    @app.route("/data")
    def data_page():
        return render_template("data.html", page="data")

    @app.route("/bench-static/<path:path>")
    def bench_static(path):
        return send_from_directory(BENCH_STATIC, path)

    @app.route("/favicon.ico")
    def favicon():
        # browsers and crawlers ask for /favicon.ico regardless of the <link> tags
        return send_from_directory(BENCH_STATIC, "favicon-32.png", mimetype="image/png")

    @app.route("/health")
    def health():
        return jsonify({"ok": True, "status": bench.status})

    # ---- API: status / live -------------------------------------------------------------------------
    @app.route("/api/status")
    def api_status():
        names = models_by_id()
        live = [match_summary(m, names) for m in db.rows("SELECT * FROM matches WHERE status='running'")]
        for m in live:
            runner = bench.live.get(m["id"])
            if runner is not None:
                m.update(live_fields(runner))
        queued = upcoming(names)
        recent = [match_summary(m, names) for m in db.rows(
            "SELECT * FROM matches WHERE status IN ('completed','error') ORDER BY finished_at DESC LIMIT 12")]
        counts = db.row("SELECT SUM(status='queued') AS queued, SUM(status='completed') AS completed, "
                        "SUM(status='running') AS running FROM matches")
        holds = [{"model_id": k, "name": name_of(names, k), "signal": h["signal"],
                  "placed_at": h["placed_at"]} for k, h in bench.held_models().items()]
        return jsonify({"status": bench.status, "detail": bench.status_detail, "live": live, "queued": queued,
                        "holds": holds,
                        "recent": recent, "counts": counts,
                        "settings": {k: bench.settings.get(k) for k in ("game_mode", "team", "legs",
                                                                        "max_tool_calls_per_turn",
                                                                        "turn_time_limit", "budget_usd_per_game")}})

    @app.route("/api/matches")
    def api_matches():
        """Archive of finished games, newest first. Filters: model, tournament, result (decisive|draw),
        admissible=1. Paginate with before=<finished_at of the last row>."""
        names = models_by_id()
        archived = request.args.get("archived") in ("1", "true")
        where, args = ["status='archived'" if archived else "status IN ('completed','error')"], []
        model = request.args.get("model")
        if model:
            where.append("(home_model=? OR away_model=?)")
            args += [model, model]
        tid = request.args.get("tournament", type=int)
        if tid:
            where.append("tournament_id=?")
            args.append(tid)
        result = request.args.get("result")
        if result == "draw":
            where.append("winner='draw'")
        elif result == "decisive":
            where.append("winner IN ('home','away')")
        if request.args.get("admissible") in ("1", "true"):
            where.append("admissible=1")
        before = request.args.get("before", type=float)
        if before:
            where.append("finished_at < ?")
            args.append(before)
        limit = max(1, min(100, request.args.get("limit", 30, type=int)))
        rows = db.rows(f"SELECT * FROM matches WHERE {' AND '.join(where)} ORDER BY finished_at DESC LIMIT ?",
                       tuple(args) + (limit + 1,))
        more = len(rows) > limit
        rows = rows[:limit]
        tours = {t["id"]: t["name"] for t in db.rows("SELECT id, name FROM tournaments")}
        out = []
        for m in rows:
            meta = json.loads(m["meta"]) if m.get("meta") else {}
            sm = match_summary(m, names)
            sm.pop("meta", None)
            sm["tournament_name"] = tours.get(m["tournament_id"])
            sm["admissible"] = bool(m.get("admissible")) if m.get("admissible") is not None else None
            sm["time_capped"] = bool(meta.get("time_capped"))
            sm["archive"] = meta.get("archive")
            # Tripwire: decisions the default policy made because a provider failed (None: not measured)
            pf = meta.get("provider_fallback")
            sm["provider_fallback"] = sum(pf.values()) if isinstance(pf, dict) else None
            out.append(sm)
        return jsonify({"matches": out, "next_before": rows[-1]["finished_at"] if more and rows else None})

    @app.route("/api/matches/<match_id>")
    def api_match(match_id):
        m = db.decode_match(db.row("SELECT * FROM matches WHERE id=?", (match_id,)))
        if m is None:
            abort(404)
        names = models_by_id()
        out = dict(m)
        out.update(match_summary(m, names))
        out["home_stats"], out["away_stats"] = m.get("home_stats"), m.get("away_stats")
        out["meta"] = m.get("meta")
        out["has_transcript"] = os.path.exists(transcript_path(match_id))
        t = db.row("SELECT id, name, kind FROM tournaments WHERE id=?", (m["tournament_id"],))
        out["tournament"] = t
        runner = bench.live.get(match_id)
        if runner is not None:
            out.update(live_fields(runner))
            out["live_usage"] = {side: {k: round(v, 4) if isinstance(v, float) else v
                                        for k, v in d.usage.items()} for side, d in runner.drivers.items()}
        return jsonify(out)

    _gz_cache = {}

    @app.route("/api/matches/<match_id>/state")
    def api_match_state(match_id):
        """Polled by every spectator ~1.4x/s: answers 304 when nothing changed and gzips the body."""
        tag, js = bench.live_state(match_id)
        if js is None:
            abort(404)
        etag = f'"{tag}"'
        headers = {"ETag": etag, "Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
        if etag in [t.strip() for t in request.headers.get("If-None-Match", "").split(",")]:
            return Response(status=304, headers=headers)
        if "gzip" in request.headers.get("Accept-Encoding", ""):
            body = _gz_cache.get(tag)
            if body is None:
                body = gzip.compress(js.encode("utf-8"), 5)
                _gz_cache.clear()
                _gz_cache[tag] = body
            headers["Content-Encoding"] = "gzip"
            return Response(body, mimetype="application/json", headers=headers)
        return Response(js, mimetype="application/json", headers=headers)

    @app.route("/api/matches/<match_id>/events")
    def api_match_events(match_id):
        after = request.args.get("after", 0, type=int)
        return jsonify(db.get_events(match_id, after=after, limit=1000))

    # ---- replays ----------------------------------------------------------------------------------------
    @app.route("/api/matches/<match_id>/timeline")
    def api_match_timeline(match_id):
        """One point per recorded frame (time, half, turns, score, side to move) for the replay scrubber."""
        m = db.row("SELECT status, started_at, finished_at FROM matches WHERE id=?", (match_id,))
        if m is None:
            abort(404)
        runner = bench.live.get(match_id)
        if runner is not None:
            with runner.session.lock:
                points = [dict(p) for p in runner.session.timeline]
        else:
            points = [dict(p) for p in load_timeline(match_id)]
        # frames recorded before timestamps existed: spread them evenly over the game's duration
        if points and any(p["ts"] is None for p in points) and m["started_at"] and m["finished_at"]:
            span = (m["finished_at"] - m["started_at"]) / max(1, len(points) - 1)
            for i, p in enumerate(points):
                if p["ts"] is None:
                    p["ts"] = round(m["started_at"] + i * span, 3)
        for i, p in enumerate(points):
            p["i"] = i
        return jsonify({"live": runner is not None, "frames": len(points), "points": points})

    @app.route("/api/matches/<match_id>/frames/<int:idx>")
    def api_match_frame(match_id, idx):
        """Board state at one decision. Frames are stored zlib-compressed, which is exactly HTTP 'deflate',
        and never change once written, so they're served as-is and cached forever."""
        runner = bench.live.get(match_id)
        frames = runner.session.frames if runner is not None else load_frames(match_id)
        if not 0 <= idx < len(frames):
            abort(404)
        blob = frames[idx]
        headers = {"Cache-Control": "public, max-age=31536000, immutable", "Vary": "Accept-Encoding"}
        if "deflate" in request.headers.get("Accept-Encoding", ""):
            headers["Content-Encoding"] = "deflate"
            return Response(blob, mimetype="application/json", headers=headers)
        return Response(frame_json(blob), mimetype="application/json", headers=headers)

    # replays, in the format the original botbowl Angular replay viewer expects (#/game/replay/<match_id>/)
    @app.route("/replays/<match_id>")
    def api_replay(match_id):
        frames = load_frames(match_id)
        if not frames:
            abort(404)
        steps = {i: json.loads(frame_json(f)) for i, f in enumerate(frames[:100])}
        return jsonify({"replay_id": match_id, "steps": steps, "actions": {}})

    @app.route("/steps/<match_id>/<int:from_idx>/<int:num_steps>")
    def api_replay_steps(match_id, from_idx, num_steps):
        frames = load_frames(match_id)
        last = min(len(frames), from_idx + min(num_steps, 50))
        return jsonify({i: json.loads(frame_json(frames[i])) for i in range(from_idx, last)})

    # ---- API: rankings ------------------------------------------------------------------------------
    NO_GAMES = {"played": 0, "wins": 0, "draws": 0, "losses": 0, "td_for": 0, "td_against": 0, "td_diff": 0,
                "style": {}, "sums": {}, "avg_cost": 0, "avg_tokens": 0, "win_rate": 0, "avg_latency": 0,
                "cas_per_game": 0}

    def rating_range(r):
        return {"lo": r["lo"], "hi": r["hi"]} if r else None

    @app.route("/api/leaderboard")
    def api_leaderboard():
        names = models_by_id()
        ranked = rankings()
        elo, agg = ranked["elo"], ranked["agg"]
        hl = all_health(names)
        rows = []
        for mid, info in names.items():
            a = agg.get(mid)
            if a is None and not info["enabled"]:
                continue
            rows.append({"id": mid, "name": info["name"], "provider": info["provider"], "model": info["model"],
                         "added_at": info["added_at"],
                         "enabled": bool(info["enabled"]),
                         "elo": elo.get(mid, {}).get("elo", ratings.START_ELO),
                         "elo_ci": rating_range(elo.get(mid)),
                         "history": elo.get(mid, {}).get("history", []),
                         "health": tripwire.compact(hl[mid]),
                         "setup": (lambda st: st and {k: st[k] for k in ("default", "chips", "reason")})(setup_of(mid)),
                         **(a or NO_GAMES)})
        rows.sort(key=lambda r: (-r["elo"], -r["played"], r["name"]))
        return jsonify({"models": rows, "matches": ranked["matches"],
                        "protocol_version": version.PROTOCOL_VERSION})

    @app.route("/api/models")
    def api_models():
        """Every condition with its Tripwire summary."""
        names = models_by_id()
        hl = all_health(names)
        return jsonify({"models": [{**info, "enabled": bool(info["enabled"]), "health": tripwire.compact(hl[mid])}
                                   for mid, info in sorted(names.items(), key=lambda kv: kv[1]["added_at"])]})

    @app.route("/api/health")
    def api_health():
        """The published Tripwire rules and every condition's current flags and holds."""
        names = models_by_id()
        hl = all_health(names)
        holds = [{"model_id": k, "name": name_of(names, k), **{x: h[x] for x in (
            "signal", "placed_at", "placed_by", "evidence")}} for k, h in bench.held_models().items()]
        conditions = {mid: {"name": names[mid]["name"], "enabled": bool(names[mid]["enabled"]),
                            **tripwire.compact(h)} for mid, h in hl.items()}
        summary = {}
        for c in conditions.values():
            summary[c["status"]] = summary.get(c["status"], 0) + 1
        return jsonify({"version": tripwire.HEALTH_VERSION, "thresholds": tripwire.THRESHOLDS,
                        "signals": tripwire.SIGNALS, "fallback_causes": tripwire.FALLBACK_CAUSES, "holds": holds,
                        "conditions": conditions, "summary": summary})

    @app.route("/api/models/<model_id>")
    def api_model(model_id):
        names = models_by_id()
        info = names.get(model_id)
        if info is None:
            abort(404)
        ms = completed_matches("AND (home_model=? OR away_model=?)", (model_id, model_id))
        agg = ratings.aggregate(ms).get(model_id)
        fit = rankings()["elo"].get(model_id)
        elo = {"elo": fit["elo"], "history": fit["history"]} if fit else {"elo": ratings.START_ELO, "history": []}
        # head to head
        h2h = {}
        for m in ms:
            side = "home" if m["home_model"] == model_id else "away"
            opp = m["away_model"] if side == "home" else m["home_model"]
            r = h2h.setdefault(opp, {"opponent": opp, "name": name_of(names, opp),
                                     "wins": 0, "draws": 0, "losses": 0})
            r["wins" if m["winner"] == side else ("draws" if m["winner"] == "draw" else "losses")] += 1
        recent = [match_summary(m, names) for m in db.rows(
            "SELECT * FROM matches WHERE (home_model=? OR away_model=?) AND status IN ('completed','running','error') "
            "ORDER BY COALESCE(finished_at, started_at) DESC LIMIT 30", (model_id, model_id))]
        # a sample of the model's chat and of its end-of-turn plans
        msgs = [{"text": p.get("text"), "match_id": match_id, "opponent": name_of(names, opp)}
                for p, match_id, opp in recent_events(model_id, "message", 25)]
        refl = [{**p, "match_id": match_id, "opponent": name_of(names, opp)}
                for p, match_id, opp in recent_events(model_id, "reflection", 12)]
        row = db.row("SELECT config FROM models WHERE id=?", (model_id,))
        cfg = json.loads(row["config"]) if row and row["config"] else dict(info)
        h = dict(all_health(names)[model_id])
        h["text"] = tripwire.SIGNALS
        h["fallback_causes"] = tripwire.FALLBACK_CAUSES
        return jsonify({"model": info, "about": model_info.about(cfg), "elo": elo, "elo_ci": rating_range(fit),
                        "stats": agg, "health": h, "setup": config.request_setup(cfg, bench.settings),
                        "reflections": refl, "head_to_head": sorted(h2h.values(), key=lambda r: r["name"]),
                        "recent": recent, "messages": msgs})

    @app.route("/api/tournaments")
    def api_tournaments():
        names = models_by_id()
        counts = {c["tournament_id"]: c for c in db.rows(
            "SELECT tournament_id, COUNT(*) AS total, SUM(status='completed') AS done FROM matches "
            "GROUP BY tournament_id")}
        cohorts = {}
        for mem in db.rows("SELECT tournament_id, model_id FROM placement_members ORDER BY joined_at, model_id"):
            cohorts.setdefault(mem["tournament_id"], []).append(name_of(names, mem["model_id"]))
        leader = leaders()
        out = []
        for t in db.rows("SELECT * FROM tournaments WHERE status!='merged' ORDER BY created_at DESC, id DESC"):
            c = counts.get(t["id"]) or {"total": 0, "done": 0}
            t.pop("settings", None)
            out.append({**t, "newcomers": cohorts.get(t["id"], []), "total": c["total"], "done": c["done"] or 0,
                        "leader": names.get(leader.get(t["id"]), {}).get("name"),
                        "focus_name": names.get(t["focus_model"], {}).get("name") if t["focus_model"] else None})
        return jsonify(out)

    @app.route("/api/tournaments/<int:tid>")
    def api_tournament(tid):
        t = db.row("SELECT * FROM tournaments WHERE id=?", (tid,))
        if t is None:
            abort(404)
        names = models_by_id()
        t["settings"] = json.loads(t["settings"] or "{}")
        table = ratings.standings(completed_matches("AND tournament_id=?", (tid,)))
        for r in table:
            r["name"] = name_of(names, r["model"])
        links = placement_links(tid) if t["kind"] == "placement" else {}
        matches = [with_links(m, names, links) for m in db.rows(
            "SELECT * FROM matches WHERE tournament_id=? ORDER BY seq", (tid,))]
        matches += tbc_rows(t, names)
        members = []
        if t["kind"] == "placement":
            progress, left = bench.placement_progress(tid), bench.member_top_ups(t)
            for mem in bench.placement_members(tid):
                mid = mem["model_id"]
                members.append({"model": mid, "name": name_of(names, mid),
                                "enabled": bool(names.get(mid, {}).get("enabled", True)),
                                "adaptive": bool(mem["adaptive"]), "top_ups_possible": left.get(mid, 0),
                                **{k: progress.get(mid, {}).get(k, 0) for k in (
                                    "anchor_done", "anchor_total", "top_up_done", "top_up_total", "cancelled")}})
        return jsonify({"tournament": t, "standings": table, "matches": matches, "members": members})

    # ---- API: dataset export --------------------------------------------------------------------------
    @app.route("/api/matches/<match_id>/transcript")
    def api_match_transcript(match_id):
        path = transcript_path(match_id)
        if not os.path.exists(path):
            abort(404)
        return send_file(path, mimetype="application/gzip", as_attachment=True,
                         download_name=f"botbowlbench-{match_id}.jsonl.gz")

    @app.route("/api/export/matches.jsonl")
    def api_export_matches():
        only = request.args.get("admissible")
        rows = export.iter_matches()
        if only in ("1", "true"):
            rows = (m for m in rows if m["admissible"])
        return Response(stream_with_context(export.jsonl(rows)), mimetype="application/x-ndjson",
                        headers={"Content-Disposition": "attachment; filename=matches.jsonl"})

    @app.route("/api/export/events.jsonl")
    def api_export_events():
        kinds = [k for k in request.args.get("kind", "").split(",") if k] or None
        return Response(stream_with_context(export.jsonl(export.iter_events(kinds))),
                        mimetype="application/x-ndjson",
                        headers={"Content-Disposition": "attachment; filename=events.jsonl"})

    # ---- API: admin ---------------------------------------------------------------------------------
    @app.route("/api/admin/round-robin", methods=["POST"])
    def api_admin_round_robin():
        require_admin()
        try:
            tid = bench.create_round_robin(name=request.args.get("name"))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"tournament_id": tid})

    @app.route("/api/admin/reload", methods=["POST"])
    def api_admin_reload():
        require_admin()
        added = bench.sync_models(force=True)
        bench.wake()
        return jsonify({"added": added})

    @app.route("/api/admin/requeue/<match_id>", methods=["POST"])
    def api_admin_requeue(match_id):
        require_admin()
        m = db.row("SELECT status, meta FROM matches WHERE id=?", (match_id,))
        meta = json.loads(m.get("meta") or "{}") if m else {}
        if meta.get("anchor_replacement"):
            return jsonify({"error": "replaced anchors cannot be requeued"}), 400
        if meta.get("archive"):
            return jsonify({"error": "archived conditions require a fresh competitor ID and placement"}), 400
        if m is None or m["status"] not in ("error", "cancelled"):
            return jsonify({"error": "only errored or cancelled matches can be requeued"}), 400
        repairs.requeue_fresh([match_id])   # a fresh game, not a resume
        bench.wake()
        return jsonify({"ok": True})

    @app.route("/api/admin/placements/<int:tid>/replace-anchor", methods=["POST"])
    def api_admin_replace_anchor(tid):
        require_admin()
        data = request.get_json(silent=True)
        keys = ("model_id", "held_model_id", "replacement_model_id", "reason")
        if not isinstance(data, dict) or any(not isinstance(data.get(k), str) or not data[k].strip() for k in keys):
            return jsonify({"error": "Provide model_id, held_model_id, replacement_model_id and reason"}), 400
        ids = data.get("match_ids")
        if not isinstance(ids, list) or len(ids) != 2 or any(not isinstance(mid, str) or not mid for mid in ids) \
                or ids[0] == ids[1]:
            return jsonify({"error": "Provide two distinct match_ids"}), 400
        try:
            replacements = bench.replace_held_anchor(tid, data["model_id"], data["held_model_id"],
                                                     data["replacement_model_id"], ids, data["reason"])
        except ValueError as e:
            return jsonify({"error": str(e)}), 409
        return jsonify({"replacements": replacements})

    @app.route("/api/admin/health-holds/<model_id>", methods=["POST"])
    def api_admin_place_hold(model_id):
        """Hold a condition by hand (the safe pause: unlike enabled: false it cancels nothing)."""
        require_admin()
        if db.row("SELECT id FROM models WHERE id=?", (model_id,)) is None:
            abort(404)
        if not bench.place_hold(model_id, signal="manual", placed_by="admin"):
            return jsonify({"error": "already held"}), 409
        return jsonify({"held": True})

    @app.route("/api/admin/health-holds/<model_id>/release", methods=["POST"])
    def api_admin_release_hold(model_id):
        require_admin()
        note = str((request.get_json(silent=True) or {}).get("note") or request.args.get("note") or "")
        if not bench.release_hold(model_id, released_by="admin", note=note):
            return jsonify({"error": "no active hold"}), 404
        return jsonify({"released": True})

    # ---- Kaggle benchmark games (bench/kaggle_store.py: files only, never in ratings or the archive) ----------
    @app.route("/kaggle")
    def kaggle_page():
        # the public Kaggle benchmark page, once there is one
        return render_template("kaggle.html", page="kaggle", kaggle_url=os.environ.get("KAGGLE_BENCHMARK_URL"))

    @app.route("/kaggle/<game_id>")
    def kaggle_game_page(game_id):
        s = kaggle_store.get_summary(game_id)
        if s is None:
            abort(404)
        return render_template("match.html", page="community" if s.get("community") else "kaggle", match_id=game_id,
                               api_base=f"/api/kaggle/games/{game_id}", kaggle=True, community=s.get("community"))

    def kaggle_game(game_id):
        g = kaggle_store.load(game_id)
        if g is None:
            abort(404)
        return g

    @app.route("/api/kaggle/games")
    def api_kaggle_games():
        """Kaggle games, newest first. Unscored games (admissible false) only with all=1."""
        games = kaggle_store.list_games()
        if request.args.get("all") not in ("1", "true"):
            games = [g for g in games if g.get("admissible")]
        # community entries' games have their own page (/community)
        entry = request.args.get("community")
        games = [g for g in games if (g.get("community") == entry if entry else not g.get("community"))]
        return jsonify({"games": games})

    @app.route("/api/kaggle/ratings")
    def api_kaggle_ratings():
        """The Kaggle pool's ratings, from the same games and code as the Kaggle task (bench/kaggle_pool.py). A
        separate pool: never mixed with this site's ratings."""
        tph = request.args.get("turns_per_half", 4, type=int)
        results = [r for r in kaggle_store.results() if r["turns_per_half"] == tph]
        rows = kaggle_pool.table(results) if results else []
        names = {}
        for g in kaggle_store.list_games():
            for s in ("home", "away"):
                names.setdefault(g[f"{s}_key"], g[f"{s}_model"] or g[f"{s}_name"])   # Kaggle's id
        for r in rows:
            r["name"] = names.get(r["model"], r["model"])
            r["cost"] = round(sum(x[f"{s}_cost"] for x in results for s in ("home", "away")
                                  if x[f"{s}_model"] == r["model"]), 4)
        return jsonify({"models": rows, "turns_per_half": tph, "games": len(results)})

    @app.route("/api/kaggle/results")
    def api_kaggle_results():
        """The games behind the ratings. Each run of the Kaggle task starts by reading them."""
        return jsonify({"results": kaggle_store.results()})

    @app.route("/api/kaggle/games/<game_id>")
    def api_kaggle_game(game_id):
        g = kaggle_game(game_id)
        m, s = g["match"], kaggle_store.get_summary(game_id) or {}
        out = {k: m.get(k) for k in ("home_name", "away_name", "home_model", "away_model", "home_score",
                                     "away_score", "winner", "duration", "error", "home_stats", "away_stats",
                                     "meta", "started_at", "finished_at")}
        out.update({"id": game_id, "status": "completed", "frames": len(g["frames"]), "tournament": None,
                    "has_transcript": g["has_transcript"], "kaggle": s})
        return jsonify(out)

    @app.route("/api/kaggle/games/<game_id>/events")
    def api_kaggle_events(game_id):
        after = request.args.get("after", 0, type=int)
        return jsonify([e for e in kaggle_game(game_id)["events"] if e["id"] > after][:1000])

    @app.route("/api/kaggle/games/<game_id>/timeline")
    def api_kaggle_timeline(game_id):
        points = [dict(p, i=i) for i, p in enumerate(kaggle_game(game_id)["timeline"])]
        return jsonify({"live": False, "frames": len(points), "points": points})

    @app.route("/api/kaggle/games/<game_id>/frames/<int:idx>")
    def api_kaggle_frame(game_id, idx):
        frames = kaggle_game(game_id)["frames"]
        if not 0 <= idx < len(frames):
            abort(404)
        headers = {"Cache-Control": "public, max-age=86400", "Vary": "Accept-Encoding"}
        if "deflate" in request.headers.get("Accept-Encoding", ""):
            headers["Content-Encoding"] = "deflate"
            return Response(frames[idx], mimetype="application/json", headers=headers)
        return Response(frame_json(frames[idx]), mimetype="application/json", headers=headers)

    @app.route("/api/kaggle/games/<game_id>/transcript")
    def api_kaggle_transcript(game_id):
        body = kaggle_store.transcript(game_id)
        if body is None:
            abort(404)
        return Response(body, mimetype="application/gzip", headers={
            "Content-Disposition": f"attachment; filename=botbowlbench-{game_id}.jsonl.gz"})

    @app.route("/api/kaggle/games/<game_id>/replay.zip")
    def api_kaggle_zip(game_id):
        kaggle_game(game_id)
        return send_file(kaggle_store.zip_path(game_id), mimetype="application/zip", as_attachment=True,
                         download_name=f"{game_id}.zip")

    @app.route("/api/admin/kaggle/replays", methods=["POST"])
    def api_admin_kaggle_import():
        """Import replay zips from a Kaggle run: the zip as the body, or several as multipart files.
        Optional query params ``task`` and ``run`` (the Kaggle task and run id) are kept with each game."""
        require_admin()
        extra = {k: request.args.get(k) for k in ("task", "run") if request.args.get(k)}
        uploads = [(f.filename, f.read()) for fs in request.files.listvalues() for f in fs]
        uploads = uploads or [("body", request.get_data())]
        imported, errors = [], []
        for name, data in uploads:
            try:
                imported.append(kaggle_store.import_replay(data, extra)["id"])
            except kaggle_store.ReplayError as e:
                errors.append({"file": name, "error": str(e)})
        return jsonify({"imported": imported, "errors": errors}), 200 if imported or not errors else 400

    @app.route("/api/admin/kaggle/games/<game_id>", methods=["DELETE"])
    def api_admin_kaggle_delete(game_id):
        require_admin()
        try:
            found = kaggle_store.delete(game_id)
        except KeyError:
            abort(404)
        return jsonify({"deleted": found}), 200 if found else 404

    # ---- Community entries (bench/community.py): self-run on Kaggle, verified from Kaggle, rated apart -------------
    @app.route("/community")
    def community_page():
        return render_template("community.html", page="community", bot_max=community.BOT_MAX_CHARS,
                               **community.configured())

    @app.route("/community/guide")
    def community_guide():
        return render_template("community_guide.html", page="community", bot_max=community.BOT_MAX_CHARS,
                               notes_max=community.STRATEGY_MAX_CHARS, per_day=community.REGISTRATIONS_PER_DAY,
                               **community.configured())

    @app.route("/community/example-bot.py")
    def community_example_bot():
        with open(os.path.join(os.path.dirname(community.TEMPLATE), "example_bot.py"), encoding="utf-8") as f:
            return Response(f.read(), mimetype="text/plain")

    @app.route("/community/<entry_id>")
    def community_entry_page(entry_id):
        entry = community.get(entry_id)
        if entry is None or entry["status"] == "hidden":
            abort(404)
        return render_template("community_entry.html", page="community", entry_id=entry_id)

    def body():
        return request.get_json(silent=True) or request.form or {}

    def entry_error(e):
        return jsonify({"error": str(e)}), 400

    @app.route("/api/community")
    def api_community():
        visible = db.rows("SELECT * FROM community_entries WHERE status IN ('checking','rejected') "
                          "ORDER BY created_at DESC LIMIT 30")
        return jsonify({**community.configured(), "entries": community.table(),
                        "others": [community.public(e, with_strategy=False) for e in visible],
                        "games": community.GAMES, "opponents": kaggle_pool.OPPONENTS,
                        "strategy_max": community.STRATEGY_MAX_CHARS})

    @app.route("/api/community/entries", methods=["POST"])
    def api_community_register():
        if not community.enabled():
            return jsonify({"error": "Community entries aren't open yet."}), 403
        b = body()
        try:
            entry = community.register(b.get("name"), b.get("kaggle_user"), b.get("model"), b.get("strategy"),
                                       bot=b.get("bot"), weights=b.get("weights"))
        except community.EntryError as e:
            return entry_error(e)
        return jsonify({**community.public(entry, with_strategy=True), "token": entry["token"],
                        "notebook": community.render(entry)})

    @app.route("/api/community/entries/<entry_id>")
    def api_community_entry(entry_id):
        entry = community.get(entry_id)
        if entry is None or entry["status"] == "hidden":
            abort(404)
        out = community.public(entry)
        out["game_list"] = [g for g in kaggle_store.list_games() if g.get("community") == entry_id] \
            if entry["status"] == "verified" else []
        out["rating"] = next((r for r in community.table() if r["id"] == entry_id), None)
        return jsonify(out)

    @app.route("/api/community/entries/<entry_id>/notebook", methods=["POST"])
    def api_community_notebook(entry_id):
        try:
            entry = community._authorised(entry_id, body().get("token"))
        except PermissionError:
            abort(403)
        return Response(community.render(entry), mimetype="text/x-python", headers={
            "Content-Disposition": f"attachment; filename=botbowl-bench-{entry_id}.py"})

    @app.route("/api/community/entries/<entry_id>/salt", methods=["POST"])
    def api_community_salt(entry_id):
        try:
            return jsonify(community.issue_salt(entry_id, body().get("token")))
        except PermissionError:
            abort(403)
        except community.EntryError as e:
            return entry_error(e)

    @app.route("/api/community/entries/<entry_id>/submit", methods=["POST"])
    def api_community_submit(entry_id):
        if not community.enabled():
            return jsonify({"error": "Community entries aren't open yet."}), 403
        b = body()
        try:
            entry = community.submit(entry_id, b.get("token"), b.get("notebook"))
        except PermissionError:
            abort(403)
        except community.EntryError as e:
            return entry_error(e)
        checker.wake()
        return jsonify(community.public(entry))

    @app.route("/api/admin/community/<entry_id>/<action>", methods=["POST"])
    def api_admin_community(entry_id, action):
        """hide: take an entry off the site (its games stay stored); recheck: verify it again from Kaggle."""
        require_admin()
        entry = community.get(entry_id)
        if entry is None or action not in ("hide", "recheck"):
            abort(404)
        if action == "hide":
            db.execute("UPDATE community_entries SET status='hidden' WHERE id=?", (entry_id,))
        else:
            if not entry.get("notebook"):
                return jsonify({"error": "nothing submitted yet"}), 400
            db.execute("UPDATE community_entries SET status='checking', checked_at=NULL WHERE id=?", (entry_id,))
            checker.wake()
        return jsonify(community.public(community.get(entry_id), with_strategy=True))

    @app.after_request
    def no_cache_api(resp):
        if request.path.startswith("/api/") and "Cache-Control" not in resp.headers:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    if os.environ.get('ANALYTICS_DIR'):
        try:
            from bench.analytics.api import install
            install(app)
        except ImportError:
            app.logger.warning('Analytics package unavailable; serving the core league only')
    return app
