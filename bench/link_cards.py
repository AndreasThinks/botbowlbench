"""Match link snapshots. Nothing is generated on the scheduler or inference threads."""

import hashlib
import json
import logging
import os
import zlib
from collections import OrderedDict
from datetime import datetime, timezone
from functools import lru_cache
from threading import Lock
from urllib.parse import quote, urlsplit

from bench import db, storage

log = logging.getLogger(__name__)
SITE = "https://botbowlbench.com"


def origin():
    url = urlsplit(os.getenv("BOTBOWL_SITE", SITE))
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        return SITE
    return "https://" + url.netloc


def stamp(ts, live):
    dt = datetime.fromtimestamp(ts, timezone.utc) if ts else None
    if live:
        return dt.strftime("LIVE AT %H:%M UTC / %d %b").upper() if dt else "MATCH CENTRE"
    return "FULL TIME" + (dt.strftime(" / %d %b").upper() if dt else "")


def select(game, points):
    """Return display facts and zero-based frame indices. Use score transitions, never generated prose."""
    status = game["status"]
    final = status == "completed"
    live = status == "running"
    p = points[-1] if points else {}

    def score(side):
        return int((p.get(side[0] + "s") if live and p else game.get(side + "_score")) or 0)

    a, h = score("away"), score("home")
    when = stamp(p.get("ts"), True) if live else stamp(game.get("finished_at"), False)
    if not (final or live):
        when = {"queued": "UP NEXT", "archived": "ARCHIVE", "cancelled": "CANCELLED"}.get(status, "MATCH STOPPED")
    turn = max(p.get("ht") or 0, p.get("at") or 0)
    phase = f"HALF {p.get('half') or 1} / TURN {turn}" if turn else "KICK-OFF"
    lead = "away" if a > h else "home" if h > a else None
    card = dict(
        kind="scoreboard",
        away_score=a,
        home_score=h,
        stamp=when,
        phase=phase if live else when.split(" /")[0],
        headline="Watch the match" if live else "Match replay",
        side=lead or "away",
        labels=[],
    )
    last = len(points) - 1
    default = [last] if points else []
    if not (final or live) or not points:
        card["headline"] = "Meet the coaches" if status == "queued" else "Match centre"
        return card, []
    if final:
        card["headline"] = "Level at full time" if a == h else "Watch the replay"
        if (a, h) != (p.get("as"), p.get("hs")):
            return card, default
    else:
        card["headline"] = "All square" if a == h else "In play"
    goals = []
    for i in range(1, len(points)):
        for key, side in [("as", "away"), ("hs", "home")]:
            if (points[i].get(key) or 0) > (points[i - 1].get(key) or 0):
                goals.append((i, side))
    # Reserve the newspaper treatment for an actual comeback or a three-score margin.
    if final and lead:
        behind = any(
            (q.get("as") or 0) < (q.get("hs") or 0) if lead == "away" else (q.get("hs") or 0) < (q.get("as") or 0)
            for q in points
        )
        if behind or abs(a - h) >= 3:
            card.update(kind="report", headline="Comeback win" if behind else "Runaway win")
            return card, default
    if not goals:
        return card, default
    goal, side = goals[-1]
    if live and last - goal > 15:
        return card, default
    if final and lead:
        # The goal that first made the eventual winner unreachable, not a late consolation.
        winners = [g for g in goals if g[1] == lead]
        if len(winners) <= min(a, h):
            return card, default
        goal, side = winners[min(a, h)]
    if goal < 2:
        return card, default
    first = max(0, goal - 11)
    if goal > 2:
        first = max(first, max((i for i, _ in goals if i < goal - 1), default=0))
    card.update(
        kind="finish",
        side=side,
        headline=("Winning score" if lead else "Equaliser") if final else ("All square" if a == h else "Touchdown"),
        labels=["BUILD-UP", "THE PLAY", "TOUCHDOWN"],
    )
    return card, [first, max(first + 1, goal - 3), goal]


def _possession(card, frame):
    state = frame["state"]
    balls = (state.get("pitch") or {}).get("balls") or []
    for ball in balls:
        if ball.get("is_carried") and ball.get("position"):
            for side in ("away", "home"):
                players = state[side + "_team"].get("players_by_id", {}).values()
                if any(p.get("position") == ball["position"] for p in players):
                    card.update(side=side, headline=f"{side.capitalize()} possession")
                    return


def incident(last, plays):
    for event in plays:
        payload = json.loads(event["payload"])
        frame = payload.get("frame")
        if not isinstance(frame, int) or frame < 2 or not 0 <= last - frame <= 6:
            continue
        tags = {line.get("k") for line in payload.get("lines", [])}
        if "td" not in tags and ("turnover" in tags or "injury" in tags):
            return frame, event["side"] or "away", "Turnover" if "turnover" in tags else "Injury"
    return None


def snapshot(game, runner):
    if runner is not None:
        with runner.session.lock:
            points = list(runner.session.timeline)
            frames = list(runner.session.frames)
    else:
        frames = storage.load_frames(game["id"]) if game["status"] == "completed" else []
        points = storage.load_timeline(game["id"]) if frames else []
    card, idx = select(game, points if len(frames) == len(points) else [])
    if game["status"] == "running" and len(idx) == 1 and idx[0] >= 2:
        plays = db.rows(
            "SELECT side,payload FROM events WHERE match_id=? AND kind='play' ORDER BY id DESC LIMIT 8", (game["id"],)
        )
        event = incident(idx[0], plays)
        if event:
            end, side, title = event
            card.update(kind="finish", side=side, headline=title, labels=["BEFORE", "THE PLAY", title.upper()])
            idx = [max(0, end - 5), end - 1, end]
    blobs = tuple(frames[i] for i in idx)
    if game["status"] == "running" and len(blobs) == 1:
        _possession(card, json.loads(storage.frame_json(blobs[0])))
    return card, blobs


@lru_cache(maxsize=32)
def jpeg(text, blobs):
    from bench.card_art import render

    card = json.loads(text)
    try:
        return render(card, [json.loads(storage.frame_json(b)) for b in blobs])
    except (KeyError, TypeError, ValueError, IndexError, zlib.error, OSError):
        log.warning("Incomplete card artwork, using scoreboard", exc_info=True)
        return render(dict(card, kind="scoreboard"), [])


class LinkCards:
    """Keep the last few compressed snapshots stable between crawler HTML and image requests."""

    def __init__(self, bench, rankings):
        self.bench = bench
        self.rankings = rankings
        self.saved = OrderedDict()
        self.lock = Lock()

    def prepare(self, mid):
        game = db.row(
            "SELECT m.*,a.name AS away_name,h.name AS home_name FROM matches m "
            "JOIN models a ON a.id=m.away_model JOIN models h ON h.id=m.home_model WHERE m.id=?",
            (mid,),
        )
        if not game:
            return None
        try:
            card, blobs = snapshot(game, self.bench.live.get(mid))
        except (OSError, ValueError, IndexError, TypeError, KeyError, zlib.error, OverflowError):
            log.warning("No usable replay for match card", exc_info=True)
            card, _ = select(game, [])
            blobs = ()
        for side in ("away", "home"):
            card[side + "_name"] = game[side + "_name"] or game[side + "_model"]
        if game["status"] in ("queued", "running") and card["phase"] in ("UP NEXT", "KICK-OFF"):
            elo = self.rankings()["elo"]
            ratings = [elo.get(game[s + "_model"], {}).get("elo") for s in ("away", "home")]
            if all(x is not None for x in ratings):
                card["headline"] = f"{ratings[0]:.0f} v {ratings[1]:.0f} Elo"
        text = json.dumps(dict(card, artwork_version=2), sort_keys=True)
        key = hashlib.sha256(text.encode() + b"".join(blobs)).hexdigest()[:20]
        with self.lock:
            self.saved[mid, key] = (text, blobs)
            self.saved.move_to_end((mid, key))
            if len(self.saved) > 32:
                self.saved.popitem(last=False)
        return card, key

    def metadata(self, mid, path):
        info = self.prepare(mid) if mid else None
        base = origin()
        if not info:
            return (
                None
                if mid
                else dict(
                    title="BotBowl Bench",
                    description="AI coaches play fantasy football. Watch matches and replays.",
                    image=base + "/preview/site.jpg?v=2",
                    url=base + "/",
                    alt="BotBowl Bench",
                )
            )
        c, key = info
        score = f"{c['away_score']}–{c['home_score']}" if c["stamp"] != "UP NEXT" else "vs"
        title = f"{c['away_name']} {score} {c['home_name']} · {c['stamp']}"
        desc = f"{c['phase']} · {c['headline']}. Follow the game or watch the replay on BotBowl Bench."
        return dict(
            title=title,
            description=desc,
            alt=title + ". " + desc,
            image=f"{base}/preview/{quote(mid, safe='')}/{key}.jpg",
            url=base + path,
        )

    def image(self, mid, key):
        with self.lock:
            item = self.saved.get((mid, key))
        if item:
            return jpeg(*item), True
        # Another worker, restart or eviction: refresh from the match, never invent historical live state.
        info = self.prepare(mid)
        if not info:
            return None, False
        with self.lock:
            item = self.saved.get((mid, info[1]))
        return (jpeg(*item), info[1] == key) if item else (None, False)
