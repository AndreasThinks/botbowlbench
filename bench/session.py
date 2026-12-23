"""
Runs a single botbowl game between two "seats" and bridges each seat to an asynchronous agent.

The botbowl engine is synchronous: it calls ``agent.act(game)`` whenever it needs a decision. A
:class:`Seat` is a botbowl Agent whose ``act`` blocks until the seat's driver (an LLM talking to the
MCP tools) submits an action. Tool calls from the driver therefore only ever touch the game while
the game thread is parked inside ``act`` for that seat, so no locking of the game itself is needed.
"""
import io
import json
import pickle
import random
import threading
import time
import traceback
import zlib
from collections import Counter
from dataclasses import dataclass
from typing import Callable, List, Optional

from botbowl.core.game import Game
from botbowl.core.load import load_config, load_rule_set, load_team_by_filename
from botbowl.core.model import Action, Agent
from botbowl.core.procedure import Block, Reroll, Setup
from botbowl.core.table import ActionType, OutcomeType

from bench import render
from bench.transcript import NullTranscript


@dataclass
class Decision:
    seq: int
    key: str          # "episode" key: a new key means the driver starts a fresh conversation
    proc: str
    our_turn: bool


def episode_key(game, team) -> (str, bool):
    proc = game.state.stack.peek()
    turn = game.current_turn()
    if turn is not None and turn.team == team and not isinstance(proc, Setup):
        tag = "b" if turn.blitz else ("q" if turn.quick_snap else "")
        return f"turn-{game.state.half}-{team.state.turn}{tag}", True
    return f"{type(proc).__name__}-{game.state.half}-{game.state.round}", False


# the model's notebook is shown at every decision, so it stays short
NOTES_MAX_CHARS = 1500


# optional yes/no decisions the engine offers mid-play: kind -> the action that takes it. A team re-roll is offered
# after a failed roll, and also after every block roll (whatever the dice show), so the two are counted apart.
# "skill" covers optional skills such as Pro, Juggernaut or Stand Firm.
OPTIONAL_CHOICES = {"reroll": ActionType.USE_REROLL, "block_reroll": ActionType.USE_REROLL,
                    "apothecary": ActionType.USE_APOTHECARY, "skill": ActionType.USE_SKILL}


def optional_choice(game) -> Optional[str]:
    """The kind of optional decision pending, if any (see OPTIONAL_CHOICES)."""
    offered = {a.action_type for a in game.state.available_actions}
    if ActionType.USE_REROLL in offered:
        proc = game.state.stack.peek()
        return "block_reroll" if isinstance(proc, Reroll) and isinstance(proc.context, Block) else "reroll"
    for kind in ("apothecary", "skill"):
        if OPTIONAL_CHOICES[kind] in offered:
            return kind
    return None


def fallback_action(game, team) -> Action:
    """A safe, legal default used on timeouts, budget exhaustion and repeated illegal moves."""
    available = game.state.available_actions
    types = {a.action_type: a for a in available}
    if ActionType.END_SETUP in types and game.is_setup_legal(team):
        return Action(ActionType.END_SETUP)
    for a in available:
        if a.action_type.name.startswith("SETUP_FORMATION_"):
            return Action(a.action_type)
    for t in [ActionType.END_TURN, ActionType.END_PLAYER_TURN, ActionType.SELECT_NONE, ActionType.HEADS,
              ActionType.RECEIVE, ActionType.SELECT_DEFENDER_DOWN, ActionType.SELECT_DEFENDER_STUMBLES,
              ActionType.SELECT_PUSH, ActionType.SELECT_BOTH_DOWN, ActionType.SELECT_ATTACKER_DOWN,
              ActionType.DONT_USE_REROLL, ActionType.DONT_USE_APOTHECARY, ActionType.DONT_USE_SKILL,
              ActionType.DONT_USE_BRIBE]:
        if t in types:
            return Action(t)
    choices = [a for a in available if a.action_type != ActionType.PLACE_PLAYER] or available
    choice = random.choice(choices)
    position = random.choice(choice.positions) if choice.positions else None
    player = random.choice(choice.players) if choice.players else None
    return Action(choice.action_type, position=position, player=player)


def timeline_point(data: dict, ts: Optional[float]) -> dict:
    """Compact per-frame index entry, computed from botbowl's game JSON (so it also works for old frames)."""
    st = data["state"]
    home, away = st["home_team"], st["away_team"]
    side = None
    if st.get("current_team_id") == home["team_id"]:
        side = "home"
    elif st.get("current_team_id") == away["team_id"]:
        side = "away"
    return {"ts": round(ts, 3) if ts else None, "half": st.get("half"), "ht": home["state"]["turn"],
            "at": away["state"]["turn"], "hs": home["state"]["score"], "as": away["state"]["score"], "side": side,
            "over": bool(st.get("game_over"))}


class BenchGame(Game):
    """botbowl's Game, plus a spectator frame at the moment of a touchdown.

    Frames are otherwise taken only when a seat has a decision to make, and the next decision after a
    touchdown is the kick-off setup, by which time the board has been cleared: the scoring move would
    never be seen. Defined at module level so checkpoints still pickle."""

    def report(self, outcome) -> None:
        super().report(outcome)
        if outcome.outcome_type == OutcomeType.TOUCHDOWN and isinstance(self.home_agent, Seat):
            self.home_agent.session.on_touchdown(outcome.team)


def rng_seed(seed: int):
    """A match seed as numpy takes it: as it is up to 32 bits, a wider one (community entries) as its 32-bit words."""
    if 0 <= seed < 2 ** 32:
        return seed
    return [(seed >> shift) & 0xFFFFFFFF for shift in range(0, max(seed.bit_length(), 1), 32)]


def action_record(game, action) -> Optional[list]:
    """One action handed to the engine, in a form that survives a reload of the teams (player ids are new uuids
    every time a roster is loaded): [action type, x, y, player] with the player as "H3"/"A3" (team, shirt number).
    Replaying every record in order through a game with the same seed and settings reproduces it exactly
    (bench/replay_check.py)."""
    if action is None:
        return None
    pos, p = action.position, action.player
    who = None if p is None else ("H" if p.team is game.state.home_team else "A") + str(p.nr)
    return [action.action_type.name, None if pos is None else pos.x, None if pos is None else pos.y, who]


class Seat(Agent):
    """A botbowl Agent whose decisions are supplied by an external driver thread."""

    def __init__(self, session: "GameSession", side: str, name: str):
        super().__init__(name, human=False)
        self.session = session
        self.side = side
        self.team = None
        self.cond = threading.Condition()
        self.decision: Optional[Decision] = None   # set while a decision is pending
        self._seq = 0
        self._action: Optional[Action] = None
        self.autopilot = False                     # every decision uses the fallback
        self.autopilot_key: Optional[str] = None   # decisions in this episode use the fallback
        # why the fallback plays (bench.health.FALLBACK_CAUSES): each forced action is also counted as
        # counters["forced:<cause>"], so provider outages can be told apart from the model's own budget limits
        self.autopilot_reason: Optional[str] = None
        self.fallback_cause: Optional[str] = None  # for autopilot_key
        self.counters = Counter()
        self.report_cursor = 0                     # reports already shown to this seat
        self.msg_cursor = 0                        # opponent messages already shown to this seat
        self.notes = ""                            # the model's notebook: kept for this game only

    # ---- game-thread side ------------------------------------------------------------------
    def new_game(self, game, team):
        self.team = team

    def end_game(self, game):
        with self.cond:
            self.cond.notify_all()

    def act(self, game):
        kind = optional_choice(game)
        action = self._act(game)
        if self.session.engine_actions is not None:
            self.session.engine_actions.append(action_record(game, action))
        if kind is not None:   # a forced/default action declines, and counts as declining
            self.counters["offers:" + kind] += 1
            if action is not None and action.action_type == OPTIONAL_CHOICES[kind]:
                self.counters["taken:" + kind] += 1
        return action

    def _act(self, game):
        key, our_turn = episode_key(game, self.team)
        self.session.on_decision(self)
        if our_turn:
            self.session.maybe_checkpoint(self.side, key)
        if self.autopilot or self.autopilot_key == key or self.session.aborted:
            self.counters["forced_actions"] += 1
            self.counters["forced:" + self._forced_cause(key)] += 1
            return fallback_action(game, self.team)
        with self.cond:
            self._seq += 1
            self.decision = Decision(self._seq, key, type(game.state.stack.peek()).__name__, our_turn)
            self._action = None
            self.cond.notify_all()
            deadline = time.time() + self.session.decision_timeout
            while self._action is None and not self.autopilot and self.autopilot_key != key \
                    and not self.session.aborted and time.time() < deadline:
                self.cond.wait(min(1.0, max(0.01, deadline - time.time())))
            action = self._action
            self._action = None
            self.decision = None
            self.cond.notify_all()
        if action is None:
            self.counters["forced_actions"] += 1
            timed_out = time.time() >= deadline and not (self.autopilot or self.autopilot_key == key
                                                         or self.session.aborted)
            self.counters["forced:" + ("decision_timeout" if timed_out else self._forced_cause(key))] += 1
            if time.time() >= deadline:
                self.counters["timeouts"] += 1
                self.session.log_event(self.side, "system", {"text": "Decision timed out - default action taken."})
            return fallback_action(game, self.team)
        self.counters["actions"] += 1
        self.counters["action:" + action.action_type.name] += 1
        return action

    def _forced_cause(self, key: str) -> str:
        if self.autopilot:
            return self.autopilot_reason or "other"
        if self.autopilot_key == key:
            return self.fallback_cause or "other"
        return "aborted" if self.session.aborted else "other"

    # ---- driver-thread side ----------------------------------------------------------------
    def wait_for_decision(self, timeout: Optional[float] = None) -> Optional[Decision]:
        """Block until a decision is pending for this seat (or the game is over -> None)."""
        end = None if timeout is None else time.time() + timeout
        with self.cond:
            while self.decision is None and not self.session.finished:
                if end is not None and time.time() >= end:
                    return None
                self.cond.wait(1.0)
            return self.decision

    def submit(self, action: Action) -> Optional[Decision]:
        """Hand an action to the game and wait until this seat must decide again (None = game over)."""
        with self.cond:
            if self.decision is None:
                raise RuntimeError("No decision is pending for this seat.")
            seq = self.decision.seq
            self._action = action
            self.cond.notify_all()
            while not self.session.finished and (self.decision is None or self.decision.seq == seq):
                self.cond.wait(1.0)
            return self.decision

    def force_episode(self, key: str, cause: Optional[str] = None):
        """Let the fallback policy finish the current episode (e.g. end the turn)."""
        with self.cond:
            if cause is not None:
                self.fallback_cause = cause
            self.autopilot_key = key
            self.cond.notify_all()

    def set_autopilot(self, reason: str = "other"):
        """The fallback policy plays every remaining decision. The first reason given is kept."""
        with self.cond:
            self.autopilot = True
            self.autopilot_reason = self.autopilot_reason or reason
            self.cond.notify_all()

    def is_pending(self) -> bool:
        return self.decision is not None


class GameSession:
    """One match: owns the botbowl Game, two seats, the live snapshot, chat and event feed."""

    def __init__(self, match_id: str, home_name: str, away_name: str, game_mode: str = "5",
                 team_file: str = "human", decision_timeout: float = 600.0,
                 event_sink: Optional[Callable] = None, record_frames: bool = True,
                 max_message_len: int = 280, max_messages_per_turn: int = 2, seed: Optional[int] = None,
                 turns_per_half: Optional[int] = None):
        self.match_id = match_id
        self.decision_timeout = decision_timeout
        self.event_sink = event_sink
        self.record_frames = record_frames
        self.max_message_len = max_message_len
        self.max_messages_per_turn = max_messages_per_turn
        self.lock = threading.Lock()
        self.finished = False
        self.aborted = False
        self.error: Optional[str] = None
        self.infra_error: Optional[str] = None
        self.messages: List[dict] = []
        self.reflections: List[dict] = []
        self.action_log: dict = {"home": [], "away": []}
        # every action given to the engine, both seats, in order (action_record); None once incomplete (a game
        # resumed from a checkpoint taken before this was kept)
        self.engine_actions: Optional[list] = []
        self.time_capped = False
        self.harness_errors: List[str] = []
        self.seed = seed
        self.transcript = NullTranscript()
        self.frames: List[bytes] = []
        self.timeline: List[dict] = []   # one point per frame: time, half, turns, score, side to move
        self.latest_json: Optional[str] = None
        self.snapshot_seq = 0
        self.log_cursor = 0   # game reports already sent to the spectator play log
        self.log_point = None  # timeline point of the previous snapshot: the turn those reports belong to
        self.checkpoint_hook: Optional[Callable[[str], None]] = None   # called at the start of every team turn
        self.last_checkpoint_key: Optional[str] = None   # "<side>:<episode key>" (both teams have a turn-1-1)
        self.resumed = False

        config = load_config(f"web-{game_mode}.json")
        config.competition_mode = False   # we enforce our own budgets instead of botbowl clocks
        config.fast_mode = True
        if turns_per_half:
            config.rounds = int(turns_per_half)
        config.pathfinding_enabled = True
        config.pathfinding_directly_to_adjacent = True
        ruleset = load_rule_set(config.ruleset, all_rules=False)
        board_size = config.pitch_max
        home_team = load_team_by_filename(team_file, ruleset, board_size=board_size)
        away_team = load_team_by_filename(team_file, ruleset, board_size=board_size)
        home_team.name = home_name
        away_team.name = away_name
        home_team.bench_side = "home"
        away_team.bench_side = "away"
        self.home = Seat(self, "home", home_name)
        self.away = Seat(self, "away", away_name)
        self.game = BenchGame(match_id, home_team, away_team, self.home, self.away, config, record=False)
        if seed is not None:
            self.game.set_seed(rng_seed(seed))
        self.thread: Optional[threading.Thread] = None

    def seat(self, side: str) -> Seat:
        return self.home if side == "home" else self.away

    def opponent(self, seat: Seat) -> Seat:
        return self.away if seat is self.home else self.home

    # ---- lifecycle ---------------------------------------------------------------------------
    def start(self):
        self.thread = threading.Thread(target=self._run, name=f"game-{self.match_id[:8]}", daemon=True)
        self.thread.start()

    def _run(self):
        try:
            if self.resumed:
                self._continue_game()
            else:
                self.game.init()
            if not self.game.state.game_over:
                raise RuntimeError("Game loop exited before the game was over")
        except Exception as e:  # pragma: no cover - surfaced to the UI/DB
            self.error = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        finally:
            self._snapshot()
            self.finished = True
            for seat in (self.home, self.away):
                with seat.cond:
                    seat.cond.notify_all()

    def _continue_game(self):
        """Continue a restored game. Checkpoints are taken inside ``Seat.act``, i.e. while botbowl's step loop
        waits for an agent; this re-enters that loop at the same point."""
        game = self.game
        game.action = game._safe_act()
        if game.state.game_over:
            game._end_game()
        else:
            game.step(game.action)

    def abort(self):
        self.aborted = True
        for seat in (self.home, self.away):
            with seat.cond:
                seat.cond.notify_all()

    # ---- checkpoints (resume after a restart) ------------------------------------------------
    def maybe_checkpoint(self, side: str, episode: str):
        """Called by the game thread when a team turn starts. Nothing else touches the game then: the drivers
        only act on a pending decision, and this one isn't published yet."""
        key = f"{side}:{episode}"
        if self.checkpoint_hook is None or self.aborted or key == self.last_checkpoint_key:
            return
        self.last_checkpoint_key = key
        try:
            self.checkpoint_hook(key)
        except Exception:
            traceback.print_exc()   # a failed checkpoint only costs resumability, never the game

    def dump_game(self) -> bytes:
        f = io.BytesIO()
        _GamePickler(f).dump(self.game)
        return f.getvalue()

    def state_dict(self) -> dict:
        with self.lock:
            shared = pickle.dumps({
                "messages": self.messages, "reflections": self.reflections, "action_log": self.action_log,
                "harness_errors": self.harness_errors, "frames": self.frames, "timeline": self.timeline,
                "time_capped": self.time_capped, "engine_actions": self.engine_actions},
                protocol=pickle.HIGHEST_PROTOCOL)
        seats = {s.side: {"counters": dict(s.counters), "report_cursor": s.report_cursor,
                          "msg_cursor": s.msg_cursor, "autopilot": s.autopilot, "notes": s.notes,
                          "autopilot_reason": s.autopilot_reason}
                 for s in (self.home, self.away)}
        return {"game": self.dump_game(), "shared": shared, "seats": seats, "key": self.last_checkpoint_key}

    def restore(self, state: dict):
        """Swap in a checkpointed game (call before drivers/tools are created, then :meth:`start`)."""
        self.game = _GameUnpickler(io.BytesIO(state["game"]), {"home": self.home, "away": self.away}).load()
        self.home.team = self.game.state.home_team
        self.away.team = self.game.state.away_team
        shared = pickle.loads(state["shared"])
        self.messages = shared["messages"]
        self.reflections = shared["reflections"]
        self.action_log = shared["action_log"]
        self.harness_errors = shared["harness_errors"]
        self.time_capped = shared["time_capped"]
        self.engine_actions = shared.get("engine_actions")
        # the last frame is the turn-start position; it is recorded again when the game re-enters Seat.act
        self.frames = shared["frames"][:-1]
        self.timeline = shared["timeline"][:-1]
        if shared["frames"]:
            self.latest_json = zlib.decompress(shared["frames"][-1]).decode("utf-8")
        for side, st in state["seats"].items():
            seat = self.seat(side)
            seat.counters = Counter(st["counters"])
            seat.report_cursor = st["report_cursor"]
            seat.msg_cursor = st["msg_cursor"]
            seat.autopilot = st["autopilot"]
            seat.autopilot_reason = st.get("autopilot_reason")
            seat.notes = st.get("notes", "")
        self.last_checkpoint_key = state["key"]
        self.resumed = True

    # ---- snapshots / spectators --------------------------------------------------------------
    def on_decision(self, seat: Seat):
        self._snapshot()

    def on_touchdown(self, team):
        # botbowl reports the touchdown just before adding it to the score
        self._snapshot(scorer=team)

    def _snapshot(self, scorer=None):
        try:
            reports = self.game.state.reports
            # the board only shows the latest reports: don't serialise the whole game's worth on every frame
            data = self.game.to_json(ignore_reports=True)
            data["state"]["reports"] = [r.to_json() for r in reports[-60:]]
            if scorer is not None:
                key = "home_team" if scorer == self.game.state.home_team else "away_team"
                data["state"][key]["state"]["score"] += 1
            now = time.time()
            # every line since the previous frame (so a long run keeps all its dice), and at least the last 6
            new = render.report_lines(self.game, self.log_cursor)
            older = render.report_lines(self.game, max(0, min(self.log_cursor, len(reports) - 40)), self.log_cursor)
            log = [text for _, text in older + new][-min(60, max(6, len(new))):]
            data["bench"] = {"match_id": self.match_id, "finished": self.finished, "ts": round(now, 3), "log": log}
            js = json.dumps(data)
            point = timeline_point(data, now)
            lines = render.spectator_lines(new)
            self.log_cursor = len(reports)
        except Exception:
            traceback.print_exc()
            return
        with self.lock:
            self.latest_json = js
            self.snapshot_seq += 1
            frame = None
            if self.record_frames:
                self.frames.append(zlib.compress(js.encode("utf-8"), 6))
                self.timeline.append(point)
                frame = len(self.frames) - 1
        # what happened since the previous frame, filed under the turn it happened in and keyed to the frame
        # it led to (replays seek there)
        ctx, self.log_point = self.log_point or point, point
        if lines:
            self.log_event(ctx["side"], "play", {"lines": lines, "frame": frame, "half": ctx["half"],
                                                 "ht": ctx["ht"], "at": ctx["at"], "over": point["over"]})

    # ---- chat ----------------------------------------------------------------------------------
    def post_message(self, seat: Seat, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return "Message is empty."
        if len(text) > self.max_message_len:
            text = text[: self.max_message_len]
        key, _ = episode_key(self.game, seat.team) if seat.is_pending() else ("idle", False)
        sent = sum(1 for m in self.messages if m["side"] == seat.side and m["episode"] == key)
        if sent >= self.max_messages_per_turn:
            seat.counters["messages_rejected"] += 1
            return f"Message limit reached ({self.max_messages_per_turn} per turn). Not sent."
        msg = {"side": seat.side, "text": text, "ts": time.time(), "episode": key,
               "half": self.game.state.half, "turn": seat.team.state.turn if seat.team else 0}
        with self.lock:
            self.messages.append(msg)
        seat.counters["messages_sent"] += 1
        seat.counters["message_chars"] += len(text)
        self.log_event(seat.side, "message", {"text": text})
        self.transcript.write("message", seat.side, text=text, half=msg["half"], turn=msg["turn"])
        return "Message delivered to your opponent."

    # ---- research records ------------------------------------------------------------------------
    def record_reflection(self, seat: Seat, plan: str, prediction: str, trigger: str):
        rec = {"side": seat.side, "half": self.game.state.half, "turn": seat.team.state.turn,
               "plan": plan.strip()[:1500], "prediction": prediction.strip()[:1500], "trigger": trigger,
               "ts": time.time()}
        with self.lock:
            self.reflections.append(rec)
        seat.counters["reflections"] += 1
        self.log_event(seat.side, "reflection", {"plan": rec["plan"], "prediction": rec["prediction"],
                                                 "turn": rec["turn"], "half": rec["half"], "trigger": trigger})
        self.transcript.write("reflection", seat.side, **{k: v for k, v in rec.items() if k not in ("side", "ts")})

    def last_reflection(self, seat: Seat) -> Optional[dict]:
        with self.lock:
            return next((r for r in reversed(self.reflections) if r["side"] == seat.side), None)

    def update_notes(self, seat: Seat, notes: str, via: str) -> str:
        """Replace the seat's notebook. Returns a short note for the model when the text was cut to fit."""
        text = (notes or "").strip()
        cut = len(text) > NOTES_MAX_CHARS
        text = text[:NOTES_MAX_CHARS]
        if text == seat.notes:
            return ""
        seat.notes = text
        seat.counters["notes_updates"] += 1
        half, turn = self.game.state.half, seat.team.state.turn if seat.team else 0
        self.log_event(seat.side, "notes", {"notes": text, "half": half, "turn": turn, "via": via})
        self.transcript.write("notes", seat.side, notes=text, half=half, turn=turn, via=via)
        return f" Your notebook was cut to its first {NOTES_MAX_CHARS} characters." if cut else ""

    def has_reflection(self, seat: Seat, half: int, turn: int) -> bool:
        return any(r["side"] == seat.side and r["half"] == half and r["turn"] == turn for r in self.reflections)

    def record_action(self, seat: Seat, rec: dict):
        with self.lock:
            self.action_log[seat.side].append(rec)
        self.transcript.write("action", seat.side, **rec)

    def mark_action_outcome(self, seat: Seat, turn_id, turnover: bool, touchdown: bool):
        with self.lock:
            for rec in reversed(self.action_log[seat.side]):
                if (rec["half"], rec["turn"]) != tuple(turn_id):
                    break
                if "success_est" in rec:
                    rec["turnover"] = rec["turnover"] or turnover
                    rec["touchdown"] = rec["touchdown"] or touchdown
                    self.transcript.write("action_outcome", seat.side, half=rec["half"], turn=rec["turn"],
                                          activation=rec["activation"], turnover=turnover, touchdown=touchdown)
                    break

    def harness_error(self, text: str):
        """Bugs in the bench itself: logged, never blamed on the model, and they make the game inadmissible."""
        self.harness_errors.append(text)
        self.log_event(None, "error", {"text": f"harness error: {text}"})
        self.transcript.write("harness_error", None, text=text, traceback=traceback.format_exc()[-4000:])

    def unread_messages(self, seat: Seat) -> List[str]:
        opp_side = self.opponent(seat).side
        msgs = self.messages[seat.msg_cursor:]
        seat.msg_cursor = len(self.messages)
        return [m["text"] for m in msgs if m["side"] == opp_side]

    # ---- events ----------------------------------------------------------------------------------
    def log_event(self, side: Optional[str], kind: str, payload: dict):
        if self.event_sink is not None:
            try:
                self.event_sink(self.match_id, side, kind, payload)
            except Exception:
                traceback.print_exc()


class _GamePickler(pickle.Pickler):
    """Pickles a botbowl Game without its seats (they hold threads and locks); they are re-attached on load."""

    def __init__(self, f):
        super().__init__(f, protocol=pickle.HIGHEST_PROTOCOL)

    def persistent_id(self, obj):
        return f"seat:{obj.side}" if isinstance(obj, Seat) else None


class _GameUnpickler(pickle.Unpickler):
    def __init__(self, f, seats: dict):
        super().__init__(f)
        self._seats = seats

    def persistent_load(self, pid):
        return self._seats[pid.split(":", 1)[1]]
