"""
Runs the bench inside a Kaggle Community Benchmark: one model against a fixed
opponent (a "house" model, or the scripted bot), over a few short games.

Kaggle supplies the model calls through its Model Proxy, an OpenAI-compatible endpoint, so a seat gets
:class:`KaggleLLM` instead of :class:`bench.llm.OpenRouterLLM`. The rest (prompts, tools, turn limits) is the
normal harness. The task that Kaggle runs is ``kaggle_task/bot_bowl_task.py``.

``kaggle_benchmarks`` is only imported by :func:`log_games`, so the module can be tested without it.
"""
import asyncio
import json
import logging
import os
import re
import statistics
import time
import uuid
import zipfile
from collections import Counter
from typing import List, Optional

from bench.llm import LLMError, LLMResponse, OpenRouterLLM, status_kind

REPLAY_FORMAT = 1

SCRIPTED_BOT = {"name": "Bot Bowl scripted bot", "provider": "botbowl", "bot": "scripted",
            "module": "examples.scripted_bot_example", "max_tool_calls_per_turn": 200}

# As on the site (models.yaml), but with short games, and no streaming or OpenRouter routing.
SETTINGS = {
    "game_mode": 5, "team": "human", "turns_per_half": 4,
    "max_tool_calls_per_turn": 40, "turn_time_limit": 300, "last_chance_seconds": 45, "reply_time_limit": 0,
    "max_output_tokens": 16384, "last_chance_max_tokens": 2048, "tool_choice": "required",
    "max_messages_per_turn": 2, "budget_usd_per_game": None,
}

_THINK_RE = re.compile(r"<think>\n?(.*?)\n?</think>\n*", re.S)


class KaggleRunError(RuntimeError):
    """The games can't be scored: Kaggle or the harness failed, not the model's play."""


class KaggleLLM:
    """A chat backend for Kaggle's Model Proxy (OpenAI-compatible), with the interface SeatDriver expects."""

    # Request options a model may refuse with HTTP 400, in the order they are given up.
    OPTIONAL = ("reasoning_effort", "tool_choice")

    def __init__(self, model: str, api_key: Optional[str] = None, base_url: Optional[str] = None,
                 max_tokens: int = 16384, hurry_max_tokens: int = 2048, tool_choice: str = "required",
                 timeout: float = 280.0, max_retries: int = 4, transport=None):
        import httpx
        import openai

        api_key = api_key or os.environ.get("MODEL_PROXY_API_KEY")
        base_url = base_url or os.environ.get("MODEL_PROXY_URL")
        if not api_key or not base_url:
            raise RuntimeError("MODEL_PROXY_API_KEY and MODEL_PROXY_URL are not set (run `kaggle benchmarks auth`)")
        base_url = re.sub(r"/(openapi|genai)/?$", "", base_url.rstrip("/")) + "/openapi"
        self.model = model
        self.max_tokens = max_tokens
        self.hurry_max_tokens = hurry_max_tokens
        # Forcing a tool call switches Claude's thinking off (as on OpenRouter, see models.yaml): Sonnet 5 wrote 37
        # tokens when forced and 838 of thinking on auto (Model Proxy, 2026-12-22). Auto is the site's rule for it too.
        self.tool_choice = "auto" if model.startswith("anthropic/") else tool_choice
        self.timeout = timeout
        self.max_retries = max_retries
        self.refused = set()    # options this model refused, not sent again
        self.min_throughput = None
        self.reasoning_requested = False    # every model thinks at its own default effort
        self.reasoning_listed = None
        self._openai = openai
        self.client = openai.AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=0,
                                         http_client=httpx.AsyncClient(timeout=timeout, transport=transport))

    async def aclose(self):
        await self.client.close()

    def _request(self, messages: List[dict], tools: List[dict], hurry: bool) -> dict:
        body = {"model": self.model, "messages": messages, "tools": tools, "tool_choice": self.tool_choice,
                "max_tokens": self.hurry_max_tokens if hurry else self.max_tokens}
        if hurry:
            body["reasoning_effort"] = "low"
        return {k: v for k, v in body.items() if k not in self.refused}

    def _give_up_option(self, body: dict, error: str) -> bool:
        """After an HTTP 400: stop sending the option it names, or else the next optional one. False if none is left."""
        left = [k for k in self.OPTIONAL if k in body]
        if not left:
            return False
        option = next((k for k in left if k in error), left[0])
        self.refused.add(option)
        del body[option]
        if option == "tool_choice":
            self.tool_choice = "auto"   # what the API does without the option; read by the health record
        return True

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
                if status == 400 and self._give_up_option(body, e.message):
                    continue    # the same request without the refused option, at once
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
        return OpenRouterLLM._parse(data, latency)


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


def play(model: str, games: int = 2, seed: int = 1, log=print, player: Optional[dict] = None,
         house: Optional[str] = None, opponent: Optional[dict] = None, **settings) -> List[dict]:
    """``games`` matches of ``model`` against the ``house`` model (None: the scripted bot), home and away in turn, on
    fixed seeds. Raises :class:`KaggleRunError` as soon as a game can't be scored, whichever side's calls failed.
    ``player`` and ``opponent`` replace the seats' whole configuration (tests)."""
    from bench.match import MatchRunner

    logging.getLogger("httpx").setLevel(logging.WARNING)    # one line per model call would bury the game log
    settings = {**SETTINGS, **settings}
    me = player or {"name": model, "provider": "kaggle", "model": model}
    if opponent is None:
        # the prefix keeps the two sides apart when the house model is the one being scored
        opponent = {"name": f"House team ({house})", "provider": "kaggle", "model": house} if house else SCRIPTED_BOT
    results = []
    for i in range(games):
        # each pair of games shares a seed, so the model gets both sides of it
        side, match_seed = ("home", "away")[i % 2], seed + i // 2
        home, away = (me, opponent) if side == "home" else (opponent, me)
        safe_name = re.sub(r"[^A-Za-z0-9.-]+", "-", model)
        # unique, since the same model may be run again on the same seeds; ends in the side (see conversations)
        match_id = f"kaggle-{safe_name}-{match_seed}-{uuid.uuid4().hex[:8]}-{side}"
        events, started = [], time.time()
        runner = MatchRunner(match_id, home, away, settings, seed=match_seed,
                             transcript=True, event_sink=_progress(log, side, events))
        r = runner.run()
        other = "away" if side == "home" else "home"
        save_replay(runner, r, events, side, started, house)
        if not r["meta"]["admissible"]:
            cause = (r["infra_error"] or r["error"] or runner.drivers[side].crashed or runner.drivers[other].crashed
                     or "see the log")
            raise KaggleRunError(f"game {i + 1} can't be scored "
                                 f"({', '.join(r['meta']['inadmissible_reasons'])}): {cause}")
        stats = r[f"{side}_stats"]
        results.append({"match_id": runner.match_id, "side": side, "seed": match_seed,
                        "scored": r[f"{side}_score"], "conceded": r[f"{other}_score"],
                        "margin": r[f"{side}_score"] - r[f"{other}_score"], "minutes": round(r["duration"] / 60, 1),
                        **{k: stats.get(k) or 0 for k in ("llm_calls", "prompt_tokens", "completion_tokens", "cost",
                                                     "turns", "turnovers", "invalid_tool_calls", "forced_actions")},
                        "opponent_cost": r[f"{other}_stats"].get("cost") or 0})
        log(f"game {i + 1}/{games} ({side}): {results[-1]}")
    return results


def replay_dir() -> str:
    from bench import config

    d = os.path.join(config.data_dir(), "replays")
    os.makedirs(d, exist_ok=True)
    return d


def save_replay(runner, result: dict, events: List[dict], side: str, started: float,
                house: Optional[str] = None) -> str:
    """One finished game as ``replays/<match_id>.zip``, with all the site needs to show it (kaggle_task/README.md)."""
    from bench.storage import pack_frames
    from bench.transcript import transcript_path

    match = {"format": REPLAY_FORMAT, "source": "kaggle", "match_id": runner.match_id, "scored_side": side,
             "house_model": house, "git_sha": result["meta"]["harness"]["git_sha"],
             "home_name": runner.home_cfg["name"], "away_name": runner.away_cfg["name"],
             "home_model": runner.home_cfg.get("model"), "away_model": runner.away_cfg.get("model"),
             "seed": runner.seed, "turns_per_half": runner.session.game.config.rounds,
             "started_at": started, "finished_at": time.time(), "frames": len(runner.session.frames),
             "admissible": result["meta"]["admissible"],
             **{k: result[k] for k in ("home_score", "away_score", "winner", "duration", "error", "home_stats",
                                       "away_stats", "meta")}}
    path = os.path.join(replay_dir(), f"{runner.match_id}.zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("match.json", json.dumps(match, default=str))
        z.writestr("frames.bin", pack_frames(runner.session.frames), zipfile.ZIP_STORED)   # already compressed
        z.writestr("timeline.json", json.dumps(runner.session.timeline, separators=(",", ":")))
        z.writestr("events.jsonl", "".join(json.dumps(e, default=str) + "\n" for e in events))
        if os.path.exists(transcript_path(runner.match_id)):
            z.write(transcript_path(runner.match_id), "transcript.jsonl.gz", zipfile.ZIP_STORED)
    return path


def _progress(log, side: str, events: List[dict]):
    """Event sink: keeps every event for the replay and prints the main ones."""
    def sink(match_id, who, kind, payload):
        events.append({"ts": time.time(), "side": who, "kind": kind, "payload": payload})
        if kind == "error" or (kind == "system" and who in (None, side)):
            log(f"[{match_id}] {payload.get('text')}")
        elif kind == "episode" and who == side and payload.get("our_turn"):
            log(f"[{match_id}] {payload['key']}")
    return sink


def score(results: List[dict]) -> float:
    """The leaderboard number: touchdowns scored minus conceded, per game."""
    return round(float(statistics.mean(r["margin"] for r in results)), 3)


def summary(results: List[dict]) -> dict:
    outcome = Counter("win" if r["margin"] > 0 else "loss" if r["margin"] < 0 else "draw" for r in results)
    return {"score": score(results), "wins": outcome["win"], "draws": outcome["draw"], "losses": outcome["loss"],
            "cost_usd": round(sum(r["cost"] for r in results), 4),
            "opponent_cost_usd": round(sum(r["opponent_cost"] for r in results), 4),
            "minutes": round(sum(r["minutes"] for r in results), 1)}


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
            with chats.new(f"{r['side']} seed {r['seed']}: {entry['key']}") as chat:
                for m in entry["messages"]:
                    (actors.system if m["role"] == "system" else actors.user).send(m["content"])
                for step in entry["steps"]:
                    for m in step["new_messages"]:
                        if m["role"] != "assistant":
                            actors.user.send(m["content"])
                    reply, usage = step["response"], step["usage"]
                    calls = [f"-> {c['function']['name']}({c['function']['arguments']})"
                             for c in reply["message"].get("tool_calls") or []]
                    chat.append(messages.Message(
                        "\n".join(filter(None, [reply["content"], *calls])), sender=llm,
                        _meta={"input_tokens": usage["prompt_tokens"], "output_tokens": usage["completion_tokens"],
                               # one total: the split between input and output isn't kept in the transcript
                               "output_tokens_cost_nanodollars": round(usage["cost"] * 1e9),
                               "total_backend_latency_ms": round(step["latency"] * 1000),
                               "reasoning_traces": reply["reasoning"] or None}))
