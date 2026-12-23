"""
Community bots: an entrant's own code picks the moves (bench/community.py), kept away from the game that scores it.

The bot is one Python file with a function ``act(view)``. It runs in a process of its own, never in the harness's:

* It gets a **view** of the game: the text a model would read, and the same facts as plain data (:func:`view`). It
  never gets the engine's objects, the dice seed, the salt or the entry's token.
* It answers with a **tool call**, ``{"tool": "move", "arguments": {...}}``, which goes through the same MCP tools,
  limits and penalties as a model's (``BotLLM`` is a chat backend for bench/driver.py like any other).
* It may ask the entry's registered model with ``ask(prompt)``. The harness makes the call, so keys stay out of the bot.

The process runs as an unprivileged user with an empty environment, limits on memory, processes and files, and a
system call filter that refuses sockets and tracing (:data:`CHILD`). On Kaggle the harness is root, so the bot can't
read its memory or environment, write its files or reach the network. If any of that can't be set up, the game doesn't
start.

The site never runs a bot: it stores the text, and checks games by replaying their recorded moves.
"""
import json
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import List, Optional

from botbowl.core.pathfinding import get_all_paths
from botbowl.core.table import ActionType

from bench import render
from bench.llm import LLMError, LLMResponse, ToolCall

BOT_MAX_CHARS = 60_000
START_SECONDS = 30.0        # to import the bot's file
REPLY_MAX_BYTES = 200_000
BOT_UID = 65534             # "nobody": owns nothing
PROMPT_MAX_CHARS = 60_000   # of one ask()
MAX_ASKS_PER_MOVE = 5

# Runs in the bot's process, as text given to python -c, so nothing of the harness has to be readable to it.
CHILD = r'''
import ctypes, json, os, resource, struct, sys

def confine(uid):
    resource.setrlimit(resource.RLIMIT_AS, (4 << 30, 4 << 30))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 << 20, 64 << 20))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
    os.setgroups([])
    os.setresgid(uid, uid, uid)
    os.setresuid(uid, uid, uid)
    libc = ctypes.CDLL(None, use_errno=True)
    if os.uname().machine != "x86_64":
        raise OSError("the system call filter is written for x86_64")
    # refused: socket, connect, ptrace, process_vm_readv/writev, io_uring_*, unshare, setns, bpf, userfaultfd,
    # pidfd_getfd
    refused = [41, 42, 101, 310, 311, 425, 426, 427, 272, 308, 321, 323, 438]
    LD, JEQ, JGE, RET = 0x20, 0x15, 0x35, 0x06
    DENY, ALLOW, KILL = 0x00050000 | 1, 0x7fff0000, 0x80000000
    n = len(refused)
    prog = [(LD, 0, 0, 4), (JEQ, 1, 0, 0xC000003E), (RET, 0, 0, KILL),      # another architecture's calls
            (LD, 0, 0, 0), (JGE, 0, 1, 0x40000000), (RET, 0, 0, KILL)]      # the x32 numbering
    prog += [(JEQ, n - i, 0, nr) for i, nr in enumerate(refused)]
    prog += [(RET, 0, 0, ALLOW), (RET, 0, 0, DENY)]
    code = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *p) for p in prog))

    class Fprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]

    fprog = Fprog(len(prog), ctypes.cast(code, ctypes.c_void_p))
    libc.prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    if libc.prctl(38, 1, 0, 0, 0):                                         # no new privileges
        raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS")
    if libc.prctl(22, 2, ctypes.addressof(fprog), 0, 0):                    # the filter
        raise OSError(ctypes.get_errno(), "PR_SET_SECCOMP")

def check(uid, parent, private):
    """Try what must not work."""
    import socket
    if os.getresuid() != (uid,) * 3 or os.getgroups():
        raise OSError("still privileged")
    def refused(what, f):
        try:
            f()
        except (PermissionError, FileNotFoundError):
            return
        raise OSError(what + " is still possible")
    refused("the network", lambda: socket.socket())
    refused("reading the harness's environment", lambda: open("/proc/%d/environ" % parent, "rb").read())
    refused("signalling the harness", lambda: os.kill(parent, 0))
    for path in private:
        refused("reading " + path, lambda: os.listdir(path))

out, inp = os.fdopen(os.dup(1), "w"), os.fdopen(os.dup(0), "r")
os.dup2(2, 1)                                   # the bot's prints go to stderr, not into the conversation
os.dup2(os.open("/dev/null", os.O_RDONLY), 0)

def send(msg):
    out.write(json.dumps(msg) + "\n")
    out.flush()

def receive():
    line = inp.readline()
    if not line:
        os._exit(0)
    return json.loads(line)

start = receive()
try:
    if start["confine"]:
        confine(start["uid"])
        check(start["uid"], start["parent"], start["private"])
except BaseException as e:
    send({"unsafe": "%s: %s" % (type(e).__name__, e)})
    os._exit(1)

def ask(prompt):
    """Ask the entry's registered model. Returns its reply's text. Counts against the turn's time."""
    send({"ask": str(prompt)})
    reply = receive()
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply["text"]

def explain(e):
    import traceback
    return "".join(traceback.format_exception(type(e), e, e.__traceback__))[-2000:]

import types
bot = types.ModuleType("bot")
bot.ask = ask
sys.modules["bot"] = bot
try:
    exec(compile(start["code"], "bot.py", "exec"), bot.__dict__)
    if not callable(getattr(bot, "act", None)):
        raise TypeError("the bot has no function act(view)")
except BaseException as e:
    send({"broken": explain(e)})
    os._exit(1)
send({"ready": True})
while True:
    view = receive()
    try:
        send({"call": bot.act(view)})
    except BaseException as e:
        send({"failed": explain(e)})
'''


def view(session, seat) -> dict:
    """What a bot sees: everything here is also in, or worked out from, the text and tools a model gets."""
    game, team, d = session.game, seat.team, seat.decision
    opp = game.get_opp_team(team)
    ball, ball_at = game.get_ball(), game.get_ball_position()
    carrier = game.get_ball_carrier()

    def xy(square):
        return None if square is None else [square.x, square.y]

    def player(p):
        return {"id": render.pid(p), "mine": p.team == team, "role": p.role.name, "at": xy(p.position),
                "ma": p.get_ma(), "st": p.get_st(), "ag": p.get_ag(), "av": p.get_av(),
                "skills": [s.name for s in p.get_skills()], "standing": p.position is not None and bool(p.state.up),
                "stunned": bool(p.state.stunned), "used": bool(p.state.used), "has_ball": p == carrier}

    legal = []
    for a in game.state.available_actions:
        legal.append({"action": a.action_type.name, "players": [render.pid(p) for p in a.players],
                      "squares": [xy(s) for s in a.positions],
                      "dice": list(a.block_dice) if a.block_dice else []})
    active, turn = game.state.active_player, game.current_turn()
    return {
        "side": seat.side, "my_turn": bool(d is not None and d.our_turn),
        "decision": type(game.state.stack.peek()).__name__ if not game.state.stack.is_empty() else None,
        "score": {"me": team.state.score, "opponent": opp.state.score},
        "half": game.state.half, "turn": team.state.turn, "opponent_turn": opp.state.turn,
        "turns_per_half": game.config.rounds,
        "rerolls": {"me": team.state.rerolls, "opponent": opp.state.rerolls, "used": bool(team.state.reroll_used)},
        "weather": game.state.weather.name,
        # playable squares are x = 1..width, y = 1..height
        "width": game.arena.width - 2, "height": game.arena.height - 2,
        "score_x": render.target_endzone_x(game, team), "defend_x": render.target_endzone_x(game, opp),
        "ball": None if ball_at is None else {"at": xy(ball_at), "carried_by": render.pid(carrier) if carrier else None,
                                              "on_ground": bool(ball is not None and ball.on_ground)},
        "players": [player(p) for t in (team, opp) for p in t.players],
        "active": render.pid(active) if active is not None else None,
        "available": {k: bool(turn is not None and getattr(turn, f"{k}_available"))
                      for k in ("blitz", "pass", "handoff", "foul")},
        # during set-up only: whether END_SETUP would be accepted now
        "setup_legal": bool("END_SETUP" in {o["action"] for o in legal} and game.is_setup_legal(team)),
        "legal": legal, "moves": _moves(game, team),
        "notes": seat.notes,
    }


def _moves(game, team) -> dict:
    """Where each player that can still act may go, with the chance of getting there: what get_player lists."""
    starters = {p for a in game.state.available_actions if a.action_type == ActionType.START_MOVE for p in a.players}
    out = {}
    for p in starters:
        out[render.pid(p)] = [[path.steps[-1].x, path.steps[-1].y, round(float(path.prob), 3)]
                              for path in get_all_paths(game, p)]
    return out


class BotError(RuntimeError):
    """The bot's process can't be used: it is broken, or can't be confined."""


class BotTimeout(BotError):
    """The bot didn't answer in time."""


def lock_up() -> List[str]:
    """Make the harness's own folders (replays, transcripts, the notebook with its log) readable by it alone. They
    hold the dice seeds."""
    from bench import config

    out = []
    for path in dict.fromkeys(("/kaggle/working", os.path.abspath(config.data_dir()))):
        if os.path.isdir(path):
            os.chmod(path, 0o700)
            out.append(path)
    return out


class BotProcess:
    """The bot's process, talked to in JSON lines. Not safe to use from two threads at once."""

    def __init__(self, code: str, confined: bool = True):
        if len(code) > BOT_MAX_CHARS:
            raise BotError(f"the bot is {len(code)} characters long, over the {BOT_MAX_CHARS} limit")
        if confined and os.geteuid() != 0:
            raise BotError("the bot can only be kept apart from the game when the harness runs as root, as on Kaggle")
        self.confined = confined
        private = lock_up() if confined else []
        self.proc = subprocess.Popen(
            [sys.executable, "-I", "-u", "-c", CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd="/", close_fds=True, start_new_session=True,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "OPENBLAS_NUM_THREADS": "1",
                 "OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        self._replies: "queue.Queue[bytes]" = queue.Queue(maxsize=100)
        threading.Thread(target=self._read, daemon=True).start()
        try:
            first = self.exchange({"confine": confined, "uid": BOT_UID, "parent": os.getpid(), "private": private,
                                   "code": code}, START_SECONDS)
        except BotError as e:
            raise BotError(f"the bot didn't start: {e}") from e
        if not first.get("ready"):
            self.close()
            if "unsafe" in first:
                raise BotError(f"the bot can't be kept apart from the game here ({first['unsafe']})")
            raise BotError(f"the bot doesn't load:\n{first.get('broken')}")

    def _read(self):
        try:
            while True:
                line = self.proc.stdout.readline(REPLY_MAX_BYTES)
                self._replies.put(line, timeout=60)
                if not line:
                    return
        except (OSError, ValueError, queue.Full):
            pass

    def _write(self, data: bytes):
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass    # the process is gone: the reader says so

    def exchange(self, msg: dict, timeout: float) -> dict:
        """Send ``msg`` and return the bot's reply. Raises :class:`BotError`, with the process stopped, if there is
        none in time or it isn't one."""
        while not self._replies.empty():
            self._replies.get_nowait()      # only replies to this message count
        # written from a thread: a bot that doesn't read must not hold up the harness
        threading.Thread(target=self._write, args=(json.dumps(msg).encode() + b"\n",), daemon=True).start()
        try:
            line = self._replies.get(timeout=max(0.0, timeout))
        except queue.Empty:
            self.close()
            raise BotTimeout(f"no answer within {timeout:.0f}s")
        try:
            reply = json.loads(line)
            if not isinstance(reply, dict):
                raise ValueError("not an object")
            return reply
        except (ValueError, RecursionError):
            self.close()
            raise BotError("its process ended" if not line else "it sent something that isn't an answer")

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def close(self):
        """Stop the bot and anything it started."""
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        if self.confined:
            for pid in filter(str.isdigit, os.listdir("/proc")):     # including what left its process group
                try:
                    with open(f"/proc/{pid}/status") as f:      # the folder's own owner reads as root
                        uid = next(line.split()[1] for line in f if line.startswith("Uid:"))
                    if int(uid) == BOT_UID:
                        os.kill(int(pid), signal.SIGKILL)
                except (FileNotFoundError, ProcessLookupError, StopIteration):
                    pass
        self.proc.wait(timeout=10)


class BotLLM:
    """A bot behind the interface SeatDriver expects of a model. One tool call per reply.

    A bot that crashes, answers nonsense or runs out of time is treated as a model that does: the reply has no tool
    call (three in a row end its turn), or the turn's clock runs out. ``model`` answers its ``ask()`` calls."""

    def __init__(self, seat, code: str, model=None, confined: bool = True):
        self.seat, self.code, self.model, self.confined = seat, code, model, confined
        self.min_throughput = None
        self.reasoning_requested = False
        self.reasoning_listed = None
        self.max_tokens = getattr(model, "max_tokens", None)
        self.bot: Optional[BotProcess] = BotProcess(code, confined)

    async def aclose(self):
        if self.bot is not None:
            self.bot.close()
        if self.model is not None:
            await self.model.aclose()

    async def _exchange(self, msg: dict, deadline: Optional[float]) -> dict:
        import anyio

        timeout = 300.0 if deadline is None else deadline - time.time()
        return await anyio.to_thread.run_sync(lambda: self.bot.exchange(msg, timeout))

    async def _ask(self, prompt: str, out: LLMResponse, deadline, hurry) -> dict:
        if self.model is None:
            return {"error": "this entry has no model to ask"}
        try:
            r = await self.model.chat([{"role": "user", "content": prompt[:PROMPT_MAX_CHARS]}], [], deadline=deadline,
                                      **({"hurry": True} if hurry else {}))
        except LLMError as e:
            if e.infra or e.fatal or e.deadline:
                raise
            return {"error": str(e)[:500]}
        for k in ("prompt_tokens", "completion_tokens", "cached_tokens", "reasoning_tokens", "cost"):
            setattr(out, k, getattr(out, k) + getattr(r, k))
        out.served_model, out.provider = r.served_model, r.provider
        text = (r.raw_message or {}).get("content") or r.content or ""
        out.reasoning += f"Asked the model:\n{prompt[:2000]}\n\nIt said:\n{text[:4000]}\n\n"
        return {"text": text}

    async def chat(self, messages: List[dict], tools: List[dict], deadline: Optional[float] = None,
                   hurry: bool = False) -> LLMResponse:
        import anyio

        t0, out = time.time(), LLMResponse(finish_reason="stop")
        offered = {t["function"]["name"] for t in tools}
        if offered == {"reflect"}:      # a formality between turns: nothing for a bot to decide
            return self._reply(out, t0, {"tool": "reflect", "arguments": {}})
        if self.seat.decision is None or not self.seat.is_pending():
            return self._reply(out, t0, {"tool": "get_legal_actions", "arguments": {}})
        try:
            if self.bot is None or not self.bot.alive:      # stopped earlier: it starts afresh, memory gone
                self.bot = await anyio.to_thread.run_sync(lambda: BotProcess(self.code, self.confined))
            seen = view(self.seat.session, self.seat)
            seen["text"] = messages[1]["content"]
            seen["last_result"] = messages[-1]["content"] if len(messages) > 2 else None
            seen["seconds_left"] = None if deadline is None else round(deadline - time.time(), 1)
            reply, asks = await self._exchange(seen, deadline), 0
            while "ask" in reply:
                asks += 1
                answer = {"error": f"at most {MAX_ASKS_PER_MOVE} questions per move"} if asks > MAX_ASKS_PER_MOVE \
                    else await self._ask(str(reply["ask"]), out, deadline, hurry)
                if asks > 4 * MAX_ASKS_PER_MOVE:
                    raise BotError("it kept asking")
                reply = await self._exchange(answer, deadline)
        except BotTimeout as e:
            raise LLMError(f"the bot gave {e}", deadline=deadline is not None, timeout=deadline is None)
        except BotError as e:
            out.content, out.latency = f"The bot failed: {e}", time.time() - t0
            out.raw_message = {"role": "assistant", "content": out.content}
            return out
        except LLMError:
            self.bot.close()        # it is still waiting for its answer
            raise
        if "failed" in reply:
            out.content = f"The bot failed:\n{str(reply['failed'])[-2000:]}"
            out.latency, out.raw_message = time.time() - t0, {"role": "assistant", "content": out.content}
            return out
        return self._reply(out, t0, reply.get("call"))

    @staticmethod
    def _reply(out: LLMResponse, t0: float, call) -> LLMResponse:
        error = None
        if not isinstance(call, dict) or not isinstance(call.get("tool"), str) \
                or not isinstance(call.get("arguments") or {}, dict):
            error, call = "act(view) must return {\"tool\": name, \"arguments\": {...}}", {"tool": "?"}
        name, args = call["tool"], dict(call.get("arguments") or {})
        if name in ("end_turn", "reflect"):     # these ask a model for a reflection, which a bot may leave out
            args = {"plan": "The bot keeps no plan.", "prediction": "The bot makes no prediction.",
                    "notes": "unchanged", **args}
        out.tool_calls = [ToolCall(id=f"bot_{uuid.uuid4().hex[:8]}", name=name, arguments=args,
                                   raw_arguments=json.dumps(args), parse_error=error)]
        out.latency = time.time() - t0
        out.raw_message = {"role": "assistant", "content": json.dumps({"tool": name, "arguments": args})}
        return out


def main():
    """Try a bot on your own computer against the scripted bot: ``python -m bench.bot_sandbox my_bot.py``."""
    import argparse

    from bench import kaggle

    p = argparse.ArgumentParser(description="Play a community bot against the scripted bot, home and away.")
    p.add_argument("file")
    args = p.parse_args()
    with open(args.file, encoding="utf-8") as f:
        code = f.read()
    os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="bot-games-"))
    print("On your computer the bot runs without the confinement it has on Kaggle (no network, no shared files).")
    BotProcess(code, confined=False).close()
    me = {"name": "your bot", "provider": "bot", "model": None, "code": code, "confined": False}
    kaggle.play("your-bot", [("scripted-bot", "home"), ("scripted-bot", "away")], seats={"your-bot": me},
                max_messages_per_turn=0)
    print("replays:", kaggle.replay_dir())


if __name__ == "__main__":
    main()
