"""
The agent loop: connects an LLM (or the random baseline) to a seat's MCP server.

For every "episode" (one of your team turns, a setup, a coin toss...) the driver starts a fresh
conversation containing the full situation, then lets the model call MCP tools until the
episode is over. Budgets (tool calls, wall time, illegal moves, money) are enforced here; when one
is exceeded the seat's fallback policy finishes the episode (usually by ending the turn).
"""
import copy
import threading
import time
import traceback
from dataclasses import dataclass
from typing import Optional

import anyio
from mcp import Client

from bench import health, render
from bench.llm import LLMError, RandomPolicy
from bench.session import NOTES_MAX_CHARS, GameSession, Seat
from bench.tools import INFO_TOOLS, INTERNAL_ERROR, RULES_PRIMER, SeatTools, build_mcp_server, is_trivial

# tools that leave the game as it is: calling them doesn't clear the illegal-call and truncation counters
PASSIVE_TOOLS = INFO_TOOLS + ("send_message", "reflect", "update_notes")


def result_text(result) -> str:
    """The text of an MCP tool result."""
    return "\n".join(getattr(c, "text", "") for c in (result.content or []))


@dataclass
class DriverLimits:
    max_tool_calls_per_turn: int = 40
    turn_time_limit: float = 300.0
    last_chance_seconds: float = 0.0  # held back from the turn for one short "act now" call; 0 = off
    reply_time_limit: float = 0.0     # a reply still running after this long is stopped and its thinking handed back
    max_illegal_streak: int = 3
    max_truncation_streak: int = 3  # finish_reason=length with no tools; separate from illegal
    max_llm_errors: int = 4
    budget_usd: Optional[float] = None
    max_messages_per_turn: int = 2   # 0 = no chat: send_message is not offered


STRATEGY_MAX_CHARS = 2000


def system_prompt(display_name: str, limits: DriverLimits, side: str, opponent_name: str = "another AI model",
                  turns_per_half: int = 8, strategy: str = "") -> str:
    """``strategy``: a community entry's own strategy notes (kaggle_task/community_entry.py), placed after the
    rules and before how the harness works, so the harness rules have the last word. Empty for the benchmark."""
    you = "H (home)" if side == "home" else "A (away)"
    reply_rule = ""
    if limits.reply_time_limit > 0:
        reply_rule = (f"- One reply may run for at most {int(limits.reply_time_limit)} seconds. A reply still thinking "
                      "then is stopped: you get back the end of\n  your thinking so far and one short reply (little "
                      "thinking) to act on it.\n")
    chat_rule = (f"- You may talk to your opponent with send_message (max {limits.max_messages_per_turn} per turn). "
                 "Spectators can read the chat." if limits.max_messages_per_turn > 0
                 else "- There is no chat with your opponent in this game.")
    strategy = (strategy or "").strip()
    if len(strategy) > STRATEGY_MAX_CHARS:
        raise ValueError(f"the strategy notes are {len(strategy)} characters, over the {STRATEGY_MAX_CHARS} limit")
    strategy_block = (f"YOUR COACH'S STRATEGY NOTES (written by whoever entered you; the rules above and below still "
                      f"apply)\n{strategy}\n\n" if strategy else "")
    return f"""You are {display_name}, the coach of a Blood Bowl team in an AI benchmark tournament. Your opponent is \
{opponent_name}, another AI model. You control the {you} players. You act ONLY by calling the provided tools (an MCP server).

{RULES_PRIMER.replace("8 turns per half", f"{turns_per_half} turns per half")}
{strategy_block}HOW THIS WORKS
- Whenever you are needed (your team turn, setup, coin toss, kick-off, block dice, re-rolls, ...) you receive the full situation.
- Call action tools (move, block, blitz, pass_ball, handoff, foul, take_action, end_turn). Each returns what happened
  and your next pending decision. Resolve interrupting decisions (block dice, push squares, re-rolls) with take_action.
- Call end_turn when you are done with your turn. Unused players simply stay where they are.
- Budget: at most {limits.max_tool_calls_per_turn} tool calls and {int(limits.turn_time_limit)} seconds per turn. \
{limits.max_illegal_streak} illegal calls or {limits.max_truncation_streak} truncated replies in total since your \
last game action, or running out of budget, ends your turn automatically.
- Each decision starts a fresh conversation: you do not see your earlier messages or tool results. You do see your
  notebook and your last plan. The notebook is private, lasts for this game only and holds at most {NOTES_MAX_CHARS}
  characters: use it for rules, lessons and plans worth keeping. Rewrite it with the `notes` of end_turn (or
  update_notes at any time). Every write replaces the whole notebook, so carry over each lesson that still applies.
  You see the board at every decision, so there is no need to copy positions into it.
{reply_rule}{chat_rule}
- Always answer with a tool call. Keep any text you write very short."""  # noqa: E501 (the prompt's own line breaks)


class SeatDriver:
    def __init__(self, session: GameSession, seat: Seat, llm, display_name: str, limits: DriverLimits,
                 opponent_name: str = "another AI model", strategy: str = ""):
        self.session = session
        self.strategy = strategy or ""
        self.opponent_name = opponent_name
        self.seat = seat
        self.llm = llm
        self.display_name = display_name
        self.limits = limits
        self.tools = SeatTools(session, seat, max_illegal=limits.max_illegal_streak)
        self.usage = {"llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0,
                      "reasoning_tokens": 0, "cost": 0.0, "latency": 0.0, "tool_calls": 0, "llm_errors": 0,
                      "no_tool_replies": 0, "output_truncations": 0, "http_timeouts": 0,
                      "uncertain_spend_calls": 0, "content_filter_retries": 0, "slow_host_skips": 0,
                      "deadline_cutoffs": 0, "last_chance_calls": 0, "thinking_cuts": 0, "budget_exhausted": 0,
                      "episodes": 0, "served": {}}
        # Tripwire counters per served host (bench.health); the offline baselines make no model calls
        self.measured = not isinstance(llm, RandomPolicy)
        self.usage["health"] = health.new_record(
            reasoning_requested=bool(getattr(llm, "reasoning_requested", False)),
            reasoning_listed=getattr(llm, "reasoning_listed", None), tool_choice=getattr(llm, "tool_choice", None),
            max_tokens=getattr(llm, "max_tokens", None))
        self.unavailable = False
        self._oa_tools = []
        self.consecutive_llm_errors = 0
        self.thread: Optional[threading.Thread] = None
        self.crashed: Optional[str] = None
        # while a model call is in flight, for spectators: when it started, when the turn's clock runs out, and
        # (streamed replies) how much text has arrived and its latest stretch
        self.waiting: Optional[dict] = None
        if hasattr(llm, "stream_sink"):
            llm.stream_sink = self._on_stream

    # ---- checkpoints -------------------------------------------------------------------------------
    def state_dict(self) -> dict:
        return {"usage": copy.deepcopy(self.usage), "unavailable": self.unavailable, "crashed": self.crashed,
                "consecutive_llm_errors": self.consecutive_llm_errors,
                "consecutive_illegal": self.tools.consecutive_illegal}

    def restore(self, state: dict):
        self.usage.update(copy.deepcopy(state["usage"]))
        if "health" not in state["usage"]:
            # a checkpoint from before the health counters: the game so far was never counted
            self.usage["health"]["coverage"] = "partial"
        self.unavailable = state["unavailable"]
        self.crashed = state["crashed"]
        self.consecutive_llm_errors = state["consecutive_llm_errors"]
        self.tools.consecutive_illegal = state["consecutive_illegal"]

    # ---- threading -----------------------------------------------------------------------------
    def start(self):
        self.thread = threading.Thread(target=self._thread_main, name=f"driver-{self.seat.side}", daemon=True)
        self.thread.start()

    def _thread_main(self):
        try:
            anyio.run(self.run)
        except BaseException as e:  # never let a driver stall the game
            self.crashed = f"{type(e).__name__}: {e}"
            traceback.print_exc()
            self.session.log_event(self.seat.side, "error", {"text": f"Agent crashed: {self.crashed}. "
                                                                     "Default actions will be used."})
        finally:
            self.seat.set_autopilot("agent_crash" if self.crashed else "other")

    def _auto_finish(self, key, reason: str, cause: str, rest_of_game: bool = False):
        """A budget ran out: say so, and let the fallback policy finish this episode (``cause``: see
        bench.health.FALLBACK_CAUSES), or every remaining decision once the game's money is spent."""
        self.seat.counters["budget_exhausted"] += 1
        self.usage["budget_exhausted"] += 1
        self.session.log_event(self.seat.side, "system", {"text": f"Auto-finishing: {reason}."})
        self.session.transcript.write("system", self.seat.side, episode=key, text=f"auto-finish: {reason}")
        if rest_of_game:
            self.seat.set_autopilot("cost_budget")
        else:
            self.seat.force_episode(key, cause)

    # ---- main loop -------------------------------------------------------------------------------
    async def run(self):
        server = build_mcp_server(self.tools)
        try:
            async with Client(server) as client:
                listed = await client.list_tools()
                oa_tools = [{"type": "function", "function": {
                    "name": t.name, "description": t.description or "",
                    "parameters": t.input_schema}} for t in listed.tools
                    if self.limits.max_messages_per_turn > 0 or t.name != "send_message"]
                self._oa_tools = oa_tools
                while True:
                    d = await anyio.to_thread.run_sync(self.seat.wait_for_decision)
                    if d is None or self.session.finished:
                        break
                    if self.seat.autopilot:
                        break
                    if d.key == self.seat.autopilot_key:
                        # the episode we just handed to the fallback policy, not yet cleared by the game thread
                        await anyio.sleep(0.05)
                        continue
                    trivial = is_trivial(self.session.game)
                    if trivial is not None:
                        self.seat.counters["auto_resolved"] += 1
                        await anyio.to_thread.run_sync(lambda: self.seat.submit(trivial))
                        continue
                    await self.play_episode(client, oa_tools, d)
        finally:
            await self.llm.aclose()

    def _intro(self, d) -> str:
        game = self.session.game
        parts = [f"YOUR NOTEBOOK:\n{self.seat.notes}" if self.seat.notes else
                 "YOUR NOTEBOOK: (empty)"]
        if self.seat.notes:
            self.seat.counters["notes_shown"] += 1
        last = self.session.last_reflection(self.seat)
        if last:
            parts.append(f"YOUR LAST PLAN (half {last['half']}, turn {last['turn']}): {last['plan']}\n"
                         f"You expected the opponent to: {last['prediction']}")
        events = render.events_since(game, self.seat.report_cursor, limit=40)
        self.seat.report_cursor = len(game.state.reports)
        if events:
            parts.append("EVENTS SINCE YOUR LAST DECISION:\n  " + "\n  ".join(events))
        msgs = self.session.unread_messages(self.seat)
        if msgs:
            parts.append("MESSAGES FROM YOUR OPPONENT:\n  " + "\n  ".join(f'"{m}"' for m in msgs))
        parts.append("CURRENT SITUATION:\n" + render.full_state_text(game, self.seat.team))
        if d.our_turn:
            parts.append("It is YOUR TURN. Plan briefly, act with the tools, then call end_turn.")
        else:
            parts.append("A decision is required from you now (see the legal options above).")
        return "\n\n".join(parts)

    def _episode_over(self, key) -> bool:
        cur = self.seat.decision
        return self.session.finished or cur is None or cur.key != key

    def _over_budget(self) -> bool:
        return self.limits.budget_usd is not None and self.usage["cost"] >= self.limits.budget_usd

    def _note_health(self, resp, kind: str, hurried: bool):
        """Count one response for the Tripwire signals (see bench.health.note_response)."""
        if not self.measured:
            return
        health.note_response(
            self.usage["health"], host=resp.provider, kind=kind, hurried=hurried, content=resp.content,
            reasoning=resp.reasoning, details=(resp.raw_message or {}).get("reasoning_details"),
            reasoning_tokens=resp.reasoning_tokens, finish_reason=resp.finish_reason, tool_calls=len(resp.tool_calls),
            bad_args=sum(1 for tc in resp.tool_calls if tc.parse_error), completion_tokens=resp.completion_tokens)

    def _record_usage(self, resp):
        u = self.usage
        u["llm_calls"] += 1
        u["prompt_tokens"] += resp.prompt_tokens
        u["completion_tokens"] += resp.completion_tokens
        u["cached_tokens"] += resp.cached_tokens
        u["reasoning_tokens"] += resp.reasoning_tokens
        u["cost"] += resp.cost
        u["latency"] += resp.latency
        u["content_filter_retries"] += resp.filtered_retries
        if resp.slow_host:
            u["slow_host_skips"] += 1
            self.session.log_event(self.seat.side, "system", {"text": (
                f"{resp.slow_host} was answering at under half of {self.llm.min_throughput:g} tokens/s: "
                f"later calls go to other hosts.")})
        if resp.served_model or resp.provider:
            k = f"{resp.served_model or '?'}@{resp.provider or '?'}"
            u["served"][k] = u["served"].get(k, 0) + 1

    async def _call_llm(self, messages, tools, key, sent, deadline=None, hurry=False, turn_ends=None):
        """One model call, fully recorded in the transcript. ``sent`` = messages already logged."""
        # cut_at: when this reply is stopped (the reply limit, or the turn's own deadline if that comes first)
        self.waiting = {"since": time.time(), "turn_ends": turn_ends, "cut_at": deadline, "chars": 0, "text": ""}
        try:
            resp = await self.llm.chat(messages, tools, deadline=deadline, **({"hurry": True} if hurry else {}))
        except LLMError as e:
            self._keep_partial(e, key)
            if e.timeout:
                self.usage["http_timeouts"] += 1
            if e.uncertain_spend:
                # no usage came back, so this call's cost is missing from usage["cost"] and the dollar cap
                self.usage["uncertain_spend_calls"] += 1
            raise
        finally:
            self.waiting = None
        self._record_usage(resp)
        self.session.transcript.write(
            "llm_call", self.seat.side, episode=key, new_messages=messages[sent:],
            response={"content": resp.content, "reasoning": resp.reasoning, "message": resp.raw_message,
                      "finish_reason": resp.finish_reason},
            usage={"prompt_tokens": resp.prompt_tokens, "completion_tokens": resp.completion_tokens,
                   "cached_tokens": resp.cached_tokens, "reasoning_tokens": resp.reasoning_tokens,
                   "cost": resp.cost},
            latency=round(resp.latency, 3), served_model=resp.served_model, provider=resp.provider,
            generation_id=resp.generation_id)
        return resp

    LIVE_TAIL = 2000   # characters of the streamed reply kept for spectators
    HANDBACK_CHARS = 6000   # characters of a cancelled reply's thinking handed back to the model

    def _handback(self) -> str:
        """The end of the thinking a cancelled reply had streamed, for the model's next call ("" if none was shown)."""
        partial = getattr(self.llm, "partial", None) or {}
        text = ((partial.get("reasoning") or "") + (partial.get("content") or "")).strip()
        if not text:
            return ""
        cut = len(text) > self.HANDBACK_CHARS
        text = text[-self.HANDBACK_CHARS:]
        return (f"\nYour thinking so far{' (the last part)' if cut else ''}:\n<<<\n{'...' if cut else ''}{text}\n>>>\n")

    def _on_stream(self, reasoning: str, content: str):
        w = self.waiting
        if w is not None:
            w["chars"] += len(reasoning) + len(content)
            w["text"] = (w["text"] + reasoning + content)[-self.LIVE_TAIL:]

    def _keep_partial(self, e: LLMError, key):
        """A reply the turn deadline cancelled still streamed some thinking: show it and keep it in the transcript."""
        partial = getattr(self.llm, "partial", None) or {}
        reasoning, content = partial.get("reasoning") or "", partial.get("content") or ""
        if not e.deadline or not (reasoning.strip() or content.strip()):
            return
        self.session.transcript.write("llm_partial", self.seat.side, episode=key, reasoning=reasoning, content=content)
        # a cancelled reply has no usage, so its tokens are estimated from the streamed text (~4 characters a token)
        since = (self.waiting or {}).get("since")
        self.session.log_event(self.seat.side, "thought", {"text": (content.strip() or reasoning.strip())[:1500],
                                                           "cut": True,
                                                           "secs": round(time.time() - since, 1) if since else None,
                                                           "tokens_est": round(len(reasoning + content) / 4)})

    async def play_episode(self, client, oa_tools, d):
        key = d.key
        t0 = time.time()
        game = self.session.game
        turn_id = (game.state.half, self.seat.team.state.turn)
        self.usage["episodes"] += 1
        self.session.log_event(self.seat.side, "episode", {"key": key, "our_turn": d.our_turn, "proc": d.proc})
        messages = [{"role": "system", "content": system_prompt(self.display_name, self.limits, self.seat.side,
                                                                self.opponent_name, game.config.rounds,
                                                                self.strategy)},
                    {"role": "user", "content": self._intro(d)}]
        self.session.transcript.write("episode", self.seat.side, episode=key, our_turn=d.our_turn, proc=d.proc,
                                      half=turn_id[0], turn=turn_id[1], messages=messages)
        sent = len(messages)
        calls = 0
        illegal_streak = 0
        truncation_streak = 0
        hurry = False   # set once a reply ran into the last-chance reserve: short replies only from then on
        short = False   # set after reply_time_limit stopped a reply: the next reply only is short, to act on it
        while not self._episode_over(key):
            reason = cause = None
            if calls >= self.limits.max_tool_calls_per_turn:
                reason, cause = f"tool-call budget ({self.limits.max_tool_calls_per_turn}) used up", "tool_budget"
            elif time.time() - t0 > self.limits.turn_time_limit:
                reason, cause = f"time limit ({int(self.limits.turn_time_limit)}s) exceeded", "turn_time"
            elif illegal_streak >= self.limits.max_illegal_streak:
                reason, cause = f"{illegal_streak} illegal/invalid calls since last game action", "illegal_streak"
            elif truncation_streak >= self.limits.max_truncation_streak:
                reason = (f"{truncation_streak} output truncations since last game action "
                          f"(output length limit reached before a tool call)")
                cause = "truncation_streak"
            elif self._over_budget():
                reason, cause = f"cost budget ${self.limits.budget_usd} for this game exhausted", "cost_budget"
            if reason:
                self._auto_finish(key, reason, cause, rest_of_game=self._over_budget())
                return
            # until the model is hurried, its replies must finish before the last-chance reserve starts, and no
            # single reply may run longer than reply_time_limit
            reserve = 0.0 if hurry else self.limits.last_chance_seconds
            deadline = t0 + self.limits.turn_time_limit - reserve
            reply_cut = None
            if self.limits.reply_time_limit > 0 and not hurry and not short \
                    and time.time() + self.limits.reply_time_limit < deadline:
                reply_cut = time.time() + self.limits.reply_time_limit
            try:
                was_short, short = short, False
                resp = await self._call_llm(messages, oa_tools, key, sent, hurry=hurry or was_short,
                                            deadline=reply_cut or deadline,
                                            turn_ends=t0 + self.limits.turn_time_limit)
                self.consecutive_llm_errors = 0
            except LLMError as e:
                def cut_off(**how):
                    self.session.transcript.write("llm_cutoff", self.seat.side, episode=key, error=error,
                                                  waited=round(time.time() - t0, 1), **how)

                error = str(e)[:2000]
                if e.deadline and reply_cut is not None:
                    # One reply ran past reply_time_limit: stop it, hand its thinking back and give the model one
                    # short reply (last-chance settings) to act on it; normal settings again after that. Without
                    # the short reply, slow thinkers started deliberating afresh and were stopped again.
                    self.usage["thinking_cuts"] += 1
                    self.session.log_event(self.seat.side, "system", {"text": (
                        f"Reply still running after {int(self.limits.reply_time_limit)}s: stopped, its thinking "
                        f"handed back.")})
                    cut_off(reply_limit=True)
                    note = (f"Your reply was still running after {int(self.limits.reply_time_limit)} seconds, so it "
                            f"was stopped.{self._handback() or ' '}Act on it now, thinking only briefly: reply with a "
                            f"tool call (your next action, or end_turn).")
                    messages.append({"role": "user", "content": note})
                    short = True
                    continue
                if e.deadline and not hurry and self.limits.last_chance_seconds > 0:
                    # The reply ran into the reserve. Cancel it and give the model one short call to act itself
                    # before the default policy takes over.
                    hurry = True
                    self.usage["deadline_cutoffs"] += int(e.uncertain_spend)   # a call was actually cancelled
                    self.usage["last_chance_calls"] += 1
                    self.session.log_event(self.seat.side, "system", {"text": (
                        f"{int(self.limits.last_chance_seconds)}s of the turn left"
                        f"{' and the reply was still running (cancelled)' if e.uncertain_spend else ''}: "
                        f"asking for a short reply.")})
                    cut_off(last_chance=True)
                    note = (f"Time is almost up: about {int(self.limits.last_chance_seconds)} seconds are left in "
                            f"this turn.{(self._handback() if e.uncertain_spend else '') or ' '}Think briefly and "
                            "reply now with a tool call: your best action, or end_turn.")
                    messages.append({"role": "user", "content": note})
                    continue
                if e.deadline:
                    # The turn's time ran out while the model was still replying. That is the time limit doing its
                    # job, not a provider fault: report it like the time-limit check above, not as an error, and
                    # don't count it towards marking the model unavailable.
                    self.usage["deadline_cutoffs"] += int(e.uncertain_spend)
                    cut_off()
                    self._auto_finish(key, f"time limit ({int(self.limits.turn_time_limit)}s) reached while "
                                           f"waiting for the model's reply", "turn_time")
                    return
                self.usage["llm_errors"] += 1
                if self.measured:
                    # the failed host only if the error named it: never the host of an earlier reply
                    health.note_error(self.usage["health"], kind=e.kind, host=e.host)
                self.consecutive_llm_errors += 1
                self.session.log_event(self.seat.side, "error", {"text": str(e)[:500]})
                self.session.transcript.write("llm_error", self.seat.side, episode=key, error=str(e)[:2000],
                                              infra=e.infra, fatal=e.fatal, timeout=e.timeout,
                                              uncertain_spend=e.uncertain_spend)
                if e.infra:
                    self.session.infra_error = str(e)[:300]
                    self.session.abort()
                    return
                if e.fatal or self.consecutive_llm_errors >= self.limits.max_llm_errors:
                    self.session.log_event(self.seat.side, "system",
                                           {"text": "Model unavailable - default actions for the rest of the game."})
                    self.unavailable = True
                    self.seat.set_autopilot("unavailable")
                else:
                    self.seat.force_episode(key, "llm_error")
                return
            self._note_health(resp, "turn" if d.our_turn else "decision", hurried=hurry or was_short)
            thought = (resp.content or "").strip() or (resp.reasoning or "").strip()
            if thought:
                # how long the reply took and how many tokens it spent, so the feed can show each thought's weight
                self.session.log_event(self.seat.side, "thought", {
                    "text": thought[:1500], "secs": round(resp.latency, 1),
                    "tokens": resp.reasoning_tokens or resp.completion_tokens})
            messages.append(resp.raw_message)
            sent = len(messages)  # the assistant message is logged as the call's response; tool results go
            #                       out with the next call's new_messages
            if not resp.tool_calls:
                if resp.truncated:
                    # Reasoning / completion budget exhausted before a tool call — not a refusal.
                    self.usage["output_truncations"] += 1
                    truncation_streak += 1
                    messages.append({"role": "user", "content":
                                     "Your previous reply was truncated (finish_reason=length) before any tool call. "
                                     "Call a tool now. Prefer a short action (get_legal_actions, take_action, or "
                                     "end_turn) over long reasoning."})
                else:
                    self.usage["no_tool_replies"] += 1
                    illegal_streak += 1
                    messages.append({"role": "user", "content": "You must respond with a tool call. "
                                     "Use get_legal_actions if unsure, or end_turn to finish your turn."})
                continue
            for tc in resp.tool_calls:
                if self._episode_over(key):
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "Skipped: phase is over."})
                    continue
                calls += 1
                self.usage["tool_calls"] += 1
                t_tool = time.time()
                if tc.parse_error:
                    text, bad = f"Error: {tc.parse_error}", True
                else:
                    try:
                        r = await client.call_tool(tc.name, tc.arguments)
                        text = result_text(r)
                        bad = (bool(r.is_error) or text.startswith("ILLEGAL")) \
                            and not text.startswith(INTERNAL_ERROR)
                    except Exception as e:
                        text, bad = f"Error calling {tc.name}: {e}", True
                if bad:
                    illegal_streak += 1
                    self.seat.counters["invalid_tool_calls"] += 1
                elif tc.name not in PASSIVE_TOOLS:
                    # A successful game action clears both counters (they are independent running totals since the last
                    # game action, not strictly consecutive).
                    # Info / chat / reflect / notes alone must not reset them (avoids infinite length retries).
                    illegal_streak = 0
                    truncation_streak = 0
                self.seat.counters["tool:" + tc.name] += 1
                self.session.log_event(self.seat.side, "tool", {
                    "name": tc.name, "args": tc.arguments, "ok": not bad, "result": text[:800]})
                waited = time.time() - t_tool
                # A tool call only takes long while the game waits for the opponent (block dice they choose,
                # a re-roll that ends the turn...). That is not this model's time: pause the turn clock.
                t0 += waited
                self.session.transcript.write("tool", self.seat.side, episode=key, call_id=tc.id, name=tc.name,
                                              args=tc.arguments, raw_args=tc.raw_arguments, ok=not bad, result=text,
                                              duration=round(waited, 3))
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": text})
        # The turn ended without end_turn (turnover / touchdown): ask once for the reflection we missed.
        if d.our_turn and not self.session.finished and not self.seat.autopilot \
                and self.seat.autopilot_key != key \
                and not self.session.has_reflection(self.seat, *turn_id):
            await self._missed_reflection(messages, client, key, sent)

    async def _missed_reflection(self, messages, client, key, sent):
        reflect_tool = [t for t in self._oa_tools if t["function"]["name"] == "reflect"]
        if not reflect_tool:
            return
        messages.append({"role": "user", "content":
                         "Your turn is over (a turnover or touchdown ended it before you called end_turn). Call "
                         "reflect(plan, prediction, notes) now: your plan for your next turn, what you expect the "
                         "opponent to do, and your notebook (or 'unchanged')."})
        # The opponent's turn is already under way and may need us (block dice, re-rolls): keep this call as
        # short as a last-chance call so it can't hold up the game.
        bound = self.limits.last_chance_seconds
        try:
            resp = await self._call_llm(messages, reflect_tool, key + "#reflect", sent, hurry=bound > 0,
                                        deadline=time.time() + bound if bound > 0 else None)
        except LLMError as e:
            self.session.transcript.write("llm_error", self.seat.side, episode=key + "#reflect", error=str(e)[:500])
            return
        self._note_health(resp, "reflection", hurried=True)
        if not resp.tool_calls:
            if resp.truncated:
                self.usage["output_truncations"] += 1
                self.session.log_event(self.seat.side, "system",
                                       {"text": "Reflection reply truncated (finish_reason=length); skipping."})
                self.session.transcript.write("system", self.seat.side, episode=key + "#reflect",
                                              text="reflect truncated: finish_reason=length")
            else:
                self.usage["no_tool_replies"] += 1
            return
        for tc in resp.tool_calls[:1]:
            if tc.name == "reflect" and not tc.parse_error:
                r = await client.call_tool("reflect", tc.arguments)
                text = result_text(r)
                self.session.transcript.write("tool", self.seat.side, episode=key + "#reflect", call_id=tc.id,
                                              name="reflect", args=tc.arguments, ok=not r.is_error, result=text)
                if not text.startswith("ILLEGAL"):
                    self.seat.counters["reflections_after_turnover"] += 1
