"""
Runs the bench inside a Kaggle Community Benchmark: one model plays short games against
the opponents that bench/kaggle_pool.py picks for it.

Kaggle supplies the model calls through its Model Proxy, an OpenAI-compatible endpoint, so a seat gets
:class:`KaggleLLM` instead of :class:`bench.llm.OpenRouterLLM`. The rest (prompts, tools, turn limits) is the
normal harness, except that tool calls travel as JSON text (see :func:`text_messages`). The task that Kaggle runs is
``kaggle_task/bot_bowl_task.py``.

``kaggle_benchmarks`` is only imported by :func:`log_games`, so the module can be tested without it.
"""
import asyncio
import json
import logging
import os
import re
import time
import uuid
import zipfile
from typing import List, Optional, Tuple

from bench.llm import LLMError, LLMResponse, OpenRouterLLM, ToolCall, status_kind

REPLAY_FORMAT = 1

SCRIPTED_BOT = {"name": "Bot Bowl scripted bot", "provider": "botbowl", "bot": "scripted",
            "module": "examples.scripted_bot_example", "max_tool_calls_per_turn": 200}

# As on the site (models.yaml), but with short games, and no streaming or OpenRouter routing.
SETTINGS = {
    "game_mode": 5, "team": "human", "turns_per_half": 4,
    "max_tool_calls_per_turn": 40, "turn_time_limit": 300, "last_chance_seconds": 45, "reply_time_limit": 0,
    "max_output_tokens": 16384, "last_chance_max_tokens": 2048,
    "max_messages_per_turn": 2, "budget_usd_per_game": None,
}

_THINK_RE = re.compile(r"<think>\n?(.*?)\n?</think>\n*", re.S)


TEXT_TOOLS = """\
HOW TO CALL A TOOL
Tool calls are plain text here. End every reply with a call, as a JSON object on its own line:
{"tool": "<name>", "arguments": {<the tool's arguments>}}
Its result comes back in the next message. Every such object in a reply is run, in order, so make one call at a time
unless the next one doesn't depend on the result, and never write a result yourself.

TOOLS
"""


def text_messages(messages: List[dict], tools: List[dict]) -> List[dict]:
    """The harness's conversation without the API's own tool calling: tools are described in the system prompt, calls
    are part of the assistant's text and results are user messages.

    Every model plays this way, because native tool calling isn't neutral on Model Proxy (checked 2026-12-22):
    GPT-6.2 Sol refuses tools while it reasons, and forcing a call switches Claude's thinking off."""
    listing = "\n".join(json.dumps({"tool": t["function"]["name"], "description": t["function"].get("description", ""),
                                    "arguments": t["function"].get("parameters") or {}}) for t in tools)
    out = []
    for m in messages:
        role, content = m["role"], m.get("content") or ""
        if role == "system":
            content = f"{content}\n\n{TEXT_TOOLS}{listing}"
        elif role == "tool":
            role, content = "user", f"TOOL RESULT:\n{content}"
        elif role == "assistant":
            content = content or "(empty reply)"     # some APIs refuse an empty turn
        if out and role == "user" and out[-1]["role"] == "user":    # and some refuse two user turns in a row
            out[-1] = {"role": "user", "content": f"{out[-1]['content']}\n\n{content}"}
        else:
            out.append({"role": role, "content": content})
    return out


def parse_text_calls(text: str) -> Tuple[str, List[ToolCall]]:
    """Splits a reply into its ``{"tool": ..., "arguments": ...}`` objects, in order, and the text around them."""
    decoder, calls, rest, done, i = json.JSONDecoder(), [], [], 0, text.find("{")
    while i >= 0:
        end = i + 1
        try:
            obj, end = decoder.raw_decode(text, i)
        except json.JSONDecodeError as e:
            obj = None
            if text.startswith('{"tool"', i):
                try:    # models sometimes leave out the call's last brace: accept it when that is all that is wrong
                    obj, end = json.loads(text[i:e.pos].rstrip() + "}"), e.pos
                except ValueError:
                    pass
        if isinstance(obj, dict) and isinstance(obj.get("tool"), str):
            args = obj.get("arguments") or {}
            ok = isinstance(args, dict)
            calls.append(ToolCall(id=f"text_{uuid.uuid4().hex[:8]}", name=obj["tool"], arguments=args if ok else {},
                                  raw_arguments=json.dumps(args),
                                  parse_error=None if ok else "arguments must be a JSON object"))
            rest.append(text[done:i])
            done = end
        i = text.find("{", end)
    rest.append(text[done:])
    # a call is often wrapped in a code block, which is empty once the call is taken out
    return re.sub(r"```(?:json)?\s*```", "", "".join(rest)).strip(), calls


class KaggleRunError(RuntimeError):
    """The games can't be scored: Kaggle or the harness failed, not the model's play."""


class WrongModel(KaggleRunError, AssertionError):
    """The task runs with another model than its entry's, as it does when Kaggle runs a pushed task with its default
    model. An AssertionError, because Kaggle lets a task whose run ends with one be run again with other models. After
    any other error it calls the task itself broken and refuses."""


class KaggleLLM:
    """A chat backend for Kaggle's Model Proxy (OpenAI-compatible), with the interface SeatDriver expects."""

    def __init__(self, model: str, api_key: Optional[str] = None, base_url: Optional[str] = None,
                 max_tokens: int = 16384, hurry_max_tokens: int = 2048, timeout: float = 280.0,
                 max_retries: int = 4, transport=None, proxy: bool = True):
        import httpx
        import openai

        api_key = api_key or os.environ.get("MODEL_PROXY_API_KEY")
        base_url = base_url or os.environ.get("MODEL_PROXY_URL")
        if not api_key or not base_url:
            raise RuntimeError("MODEL_PROXY_API_KEY and MODEL_PROXY_URL are not set (run `kaggle benchmarks auth`)")
        if proxy:
            base_url = re.sub(r"/(openapi|genai)/?$", "", base_url.rstrip("/")) + "/openapi"
        self.model = model
        self.max_tokens = max_tokens
        self.hurry_max_tokens = hurry_max_tokens
        self.timeout = timeout
        self.max_retries = max_retries
        self.low_effort = proxy     # a hurried call asks for low effort, until the model refuses the option
        self.min_throughput = None
        self.reasoning_requested = False    # every model thinks at its own default effort
        self.reasoning_listed = None
        self._openai = openai
        self.client = openai.AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=0,
                                         http_client=httpx.AsyncClient(timeout=timeout, transport=transport))

    async def aclose(self):
        await self.client.close()

    def _request(self, messages: List[dict], tools: List[dict], hurry: bool) -> dict:
        body = {"model": self.model, "messages": text_messages(messages, tools),
                "max_tokens": self.hurry_max_tokens if hurry else self.max_tokens}
        if hurry and self.low_effort:
            body["reasoning_effort"] = "low"
        return body

    async def chat(self, messages: List[dict], tools: List[dict], deadline: Optional[float] = None,
                   hurry: bool = False) -> LLMResponse:
        body = self._request(messages, tools, hurry)
        delay, attempt = 2.0, 0
        last, info = "unknown error", {"kind": None, "status": None}
        while attempt <= self.max_retries:
            t0 = time.time()
            budget = self.timeout if deadline is None else deadline - t0
            if budget <= 0:
                raise LLMError(f"{last} (no time left for a model call)", deadline=True)
            try:
                reply = await asyncio.wait_for(self.client.chat.completions.create(**body, timeout=budget), budget)
            except (asyncio.TimeoutError, self._openai.APITimeoutError):
                raise LLMError(f"no reply within {budget:.0f}s, request cancelled", uncertain_spend=True,
                               **({"deadline": True} if deadline is not None else {"timeout": True}))
            except self._openai.APIStatusError as e:
                status, last = e.status_code, f"Model Proxy HTTP {e.status_code}: {e.message[:500]}"
                if status == 400 and body.pop("reasoning_effort", None):
                    self.low_effort = False
                    continue    # the same request without it, at once
                info = {"kind": status_kind(status), "status": status}
                if status < 500 and status not in (408, 409, 429):
                    # a bad key or an empty quota is our problem and must not be scored against the model
                    raise LLMError(last, fatal=status in (401, 402, 403, 404), infra=status in (401, 402, 403), **info)
            except self._openai.APIConnectionError as e:
                last, info = f"network error: {e}", {"kind": "network", "status": None}
            else:
                data = reply.model_dump()
                message = ((data.get("choices") or [{}])[0] or {}).get("message")
                if message:
                    return self._parse(data, message, time.time() - t0)
                last, info = "Model Proxy returned a reply without a message", {"kind": "invalid_response",
                                                                                "status": 200}
            attempt += 1
            if attempt <= self.max_retries:
                if deadline is not None and time.time() + delay >= deadline:
                    break
                await asyncio.sleep(delay)
                delay *= 2
        # still rate limited after every retry: most likely the quota, so stop instead of scoring default moves
        raise LLMError(last, infra=info["status"] == 429, **info)

    @staticmethod
    def _parse(data: dict, message: dict, latency: float) -> LLMResponse:
        content = message.get("content") or ""
        thoughts = [t.strip() for t in _THINK_RE.findall(content)]
        message["content"] = _THINK_RE.sub("", content).strip() if thoughts else content
        message["reasoning"] = message.get("reasoning_content") or "\n\n".join(thoughts)
        # Model Proxy reports cost as an object, in nanodollars
        usage = data.get("usage") or {}
        cost = usage.get("cost")
        if isinstance(cost, dict):
            usage["cost"] = sum(int(cost.get(f"{k}_tokens_cost_nanodollars") or 0) for k in ("input", "output")) / 1e9
        resp = OpenRouterLLM._parse(data, latency)
        resp.raw_message = {"role": "assistant", "content": resp.content}     # sent back as the model wrote it
        resp.content, resp.tool_calls = parse_text_calls(resp.content)
        return resp


SITE = os.environ.get("BOTBOWL_SITE", "https://botbowlbench.com")


def community_salt(entry: str, token: str, site: str = SITE, tries: int = 5, wait: float = 10.0) -> str:
    """Ask the site for this run's salt (bench/community.py). Every request is counted, and only games played with
    the first salt the entry was given can be verified."""
    import requests

    for left in reversed(range(tries)):
        try:
            reply = requests.post(f"{site}/api/community/entries/{entry}/salt", json={"token": token}, timeout=30)
            if reply.status_code in (403, 404):
                raise KaggleRunError(f"the site doesn't know this entry and token ({reply.text[:200]})")
            reply.raise_for_status()
            return reply.json()["salt"]
        except (requests.RequestException, ValueError, KeyError) as e:
            if not left:
                raise KaggleRunError(f"can't get a salt from {site}: {e}") from e
            time.sleep(wait)


def entry_seat(model: str, bot: str, running: str, log=print) -> dict:
    """The seat of a community entry, from what it registered: a Kaggle model, a model of the entrant's own
    (hf:owner/name@commit, bench/own_model.py), a bot (its code, bench/bot_sandbox.py), or a bot with a model to ask.
    ``running`` is the model Kaggle runs the task with. Raises :class:`KaggleRunError` if this notebook can't play the
    entry, before any salt is asked for."""
    from bench import kaggle_pool as pool
    from bench.bot_sandbox import BotError, BotProcess

    seat = {}
    if bot:
        try:
            BotProcess(bot).close()     # it loads, and can be kept apart from the game
        except BotError as e:
            raise KaggleRunError(str(e)) from e
        log("the bot loads and is kept apart from the game")
    if model.startswith("hf:"):
        from bench import own_model
        seat = own_model.start(model, log)
    elif model:
        if pool.key(running) != pool.key(model):
            # e.g. the run Kaggle makes with its default model when the task is pushed: no games, no salt, no cost
            raise WrongModel(f"this entry is for {model}; run the task with that model, not {running}")
        seat = {"provider": "kaggle", "model": running}
    if bot:
        return {"provider": "bot", "code": bot, "asks": seat or None, "model": model or "bot"}
    return {**seat, "model": model if model.startswith("hf:") else running}


def find_model(name: str, available) -> str:
    """The Model Proxy id for ``name`` among the ``available`` ones, e.g. gpt-6.2-sol -> openai/gpt-6.2-sol."""
    def bare(m):
        return m.split("/")[-1].split("@")[0]

    if name in available:
        return name
    match = next((m for m in available if bare(m) == bare(name)), None)
    if match is None:
        offered = ", ".join(sorted(available)) or "none"
        raise KaggleRunError(f"{name} is not available to this run. Available: {offered}")
    return match


def play(model: str, fixtures: List[Tuple[str, str]], available=(), log=print, seats: Optional[dict] = None,
         entry: Optional[dict] = None, **settings) -> List[dict]:
    """Plays ``model``'s ``fixtures``, a list of (opponent, model's side) from bench/kaggle_pool.py, and returns each
    game as a row of its results file. Raises :class:`KaggleRunError` as soon as a game can't be scored, whichever
    side's calls failed. ``seats`` replaces the configuration of the named models (tests).

    ``entry``: a community entry (kaggle_task/community_entry.py), {"id", "strategy", "salt"}, and "seat" for one that
    isn't a plain Kaggle model (:func:`entry_seat`). It then plays as ``<model>+<id>``, with its strategy notes if it
    has any, nobody may chat, and the dice seeds include the salt the site handed this run."""
    from bench import kaggle_pool as pool
    from bench.match import MatchRunner

    logging.getLogger("httpx").setLevel(logging.WARNING)    # one line per model call would bury the game log
    settings, results = {**SETTINGS, **settings}, []
    salt = ""
    if entry:
        settings["max_messages_per_turn"] = 0    # a strategy prompt must not reach the opponent through chat
        salt = str(entry.get("salt") or "")

    def seat(name, proxy_id=None):
        if name in (seats or {}):
            return seats[name]
        if name == pool.SCRIPTED:
            return SCRIPTED_BOT
        return {"name": name, "provider": "kaggle", "model": proxy_id or find_model(name, available)}

    me = (entry or {}).get("seat") or seat(pool.key(model), model)
    community = None
    if entry:
        me = {**me, "name": pool.entry_key(model, entry["id"]), "strategy": entry.get("strategy") or ""}
        community = {"entry": entry["id"], "key": me["name"], "salt": salt}
    for n, (opponent, side) in enumerate(fixtures, 1):
        home, away = (me, seat(opponent)) if side == "home" else (seat(opponent), me)
        match_seed = pool.seed(me["name"] if entry else model, opponent, salt)
        safe_name = re.sub(r"[^A-Za-z0-9.-]+", "-", model)
        # unique, since a game may be played again after a failure; ends in the side (see conversations)
        match_id = f"kaggle-{safe_name}-{match_seed}-{uuid.uuid4().hex[:8]}-{side}"
        if entry:   # without the seed: the id is printed, and only the harness should know the dice
            match_id = f"community-{entry['id']}-{uuid.uuid4().hex[:12]}-{side}"
        events, started = [], time.time()

        def stop_if_unavailable(kind, payload):
            # such a game can't be scored: don't spend the other side's quota on the rest of it
            if kind == "system" and str(payload.get("text", "")).startswith("Model unavailable"):
                runner.session.abort()

        runner = MatchRunner(match_id, home, away, settings, seed=match_seed,
                             transcript=True, event_sink=_progress(log, events, stop_if_unavailable))
        r = runner.run()
        match = save_replay(runner, r, events, side, started,
                            community=community and {**community, "side": side})
        if not match["admissible"]:
            cause = (r["infra_error"] or r["error"] or runner.drivers["home"].crashed
                     or runner.drivers["away"].crashed or "see the log")
            raise KaggleRunError(f"game {n} can't be scored ({', '.join(r['meta']['inadmissible_reasons'])}): {cause}")
        results.append(pool.row(match))
        log(f"game {n}/{len(fixtures)}: {home['name']} {r['home_score']}-{r['away_score']} {away['name']}, "
            f"{r['duration'] / 60:.1f} minutes")
        for s in ("home", "away"):
            log(f"  {s}: " + json.dumps({k: r[f"{s}_stats"].get(k) or 0 for k in (
                "llm_calls", "prompt_tokens", "completion_tokens", "reasoning_tokens", "no_tool_replies", "cost",
                "turns", "turnovers", "invalid_tool_calls", "forced_actions")}))
    return results


def replay_dir() -> str:
    from bench import config

    d = os.path.join(config.data_dir(), "replays")
    os.makedirs(d, exist_ok=True)
    return d


def save_replay(runner, result: dict, events: List[dict], side: str, started: float,
                community: Optional[dict] = None) -> dict:
    """One finished game as ``replays/<match_id>.zip``, with all the site needs to show it (kaggle_task/README.md).
    Returns its ``match.json``. ``community``: the entry the game was played for, if any."""
    from bench.storage import pack_frames
    from bench.transcript import transcript_path

    match = {"format": REPLAY_FORMAT, "source": "kaggle", "match_id": runner.match_id, "scored_side": side,
             "git_sha": result["meta"]["harness"]["git_sha"],
             "home_name": runner.home_cfg["name"], "away_name": runner.away_cfg["name"],
             "home_model": runner.home_cfg.get("model"), "away_model": runner.away_cfg.get("model"),
             "seed": runner.seed, "turns_per_half": runner.session.game.config.rounds,
             "started_at": started, "finished_at": time.time(), "frames": len(runner.session.frames),
             "admissible": result["meta"]["admissible"],
             **{k: result[k] for k in ("home_score", "away_score", "winner", "duration", "error", "home_stats",
                                       "away_stats", "meta")}}
    if community:
        match["community"] = community
    actions = runner.session.engine_actions
    path = os.path.join(replay_dir(), f"{runner.match_id}.zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("match.json", json.dumps(match, default=str))
        z.writestr("frames.bin", pack_frames(runner.session.frames), zipfile.ZIP_STORED)   # already compressed
        z.writestr("timeline.json", json.dumps(runner.session.timeline, separators=(",", ":")))
        z.writestr("events.jsonl", "".join(json.dumps(e, default=str) + "\n" for e in events))
        if actions is not None:   # everything the engine was given, to replay the game (bench/replay_check.py)
            z.writestr("actions.json", json.dumps(actions, separators=(",", ":")))
        if os.path.exists(transcript_path(runner.match_id)):
            z.write(transcript_path(runner.match_id), "transcript.jsonl.gz", zipfile.ZIP_STORED)
    return match


def _progress(log, events: List[dict], check):
    """Event sink: keeps every event for the replay and prints the main ones."""
    def sink(match_id, who, kind, payload):
        events.append({"ts": time.time(), "side": who, "kind": kind, "payload": payload})
        if kind in ("error", "system"):
            log(f"[{match_id}] {who or 'game'}: {payload.get('text')}")
        elif kind == "episode" and payload.get("our_turn"):
            log(f"[{match_id}] {who}: {payload['key']}")
        check(kind, payload)
    return sink


def conversations(match_id: str) -> List[dict]:
    """A game's model calls from its transcript, one entry per decision: key, prompt messages and replies."""
    from bench.transcript import read_transcript

    side = "home" if match_id.endswith("-home") else "away"
    out, by_key = [], {}
    for rec in read_transcript(match_id):
        if rec.get("side") != side:
            continue
        if rec["type"] == "episode":
            by_key[rec["episode"]] = entry = {"key": rec["episode"], "messages": rec["messages"], "steps": []}
            out.append(entry)
        elif rec["type"] == "llm_call":
            entry = by_key.get(rec["episode"].split("#")[0])
            if entry is not None:
                entry["steps"].append(rec)
    return out


def log_games(llm, results: List[dict]):
    """Copy the games' model calls into the Kaggle run's own log, so it shows the play, tokens and cost."""
    from kaggle_benchmarks import actors, chats, messages

    for r in results:
        for entry in conversations(r["match_id"]):
            with chats.new(f"{r['home_model']} v {r['away_model']}: {entry['key']}") as chat:
                for m in entry["messages"]:
                    (actors.system if m["role"] == "system" else actors.user).send(m["content"])
                for step in entry["steps"]:
                    for m in step["new_messages"]:
                        if m["role"] != "assistant":
                            actors.user.send(m["content"])
                    reply, usage = step["response"], step["usage"]
                    chat.append(messages.Message(
                        reply["message"]["content"], sender=llm,
                        _meta={"input_tokens": usage["prompt_tokens"], "output_tokens": usage["completion_tokens"],
                               # one total: the split between input and output isn't kept in the transcript
                               "output_tokens_cost_nanodollars": round(usage["cost"] * 1e9),
                               "total_backend_latency_ms": round(step["latency"] * 1000),
                               "reasoning_traces": reply["reasoning"] or None}))
