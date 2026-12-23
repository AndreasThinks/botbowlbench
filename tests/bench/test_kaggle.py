"""The Kaggle Community Benchmark adapter (bench/kaggle.py), against a fake Model Proxy."""
import asyncio
import json
import time
import zipfile

import httpx
import pytest

pytest.importorskip("openai")

from bench import kaggle, storage  # noqa: E402
from bench import kaggle_pool as pool  # noqa: E402
from bench.driver import DriverLimits, system_prompt  # noqa: E402
from bench.llm import LLMError  # noqa: E402
from bench.session import GameSession  # noqa: E402

TOOLS = [{"type": "function", "function": {"name": "end_turn", "description": "", "parameters": {"type": "object"}}}]


def reply(content="", name="end_turn", args=None):
    text = f"{content}\n{json.dumps({'tool': name, 'arguments': args or {}})}"
    return {"id": "g1", "object": "chat.completion", "created": 1, "model": "acme/model", "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
                  "cost": {"input_tokens_cost_nanodollars": 1_000_000, "output_tokens_cost_nanodollars": 500_000}}}


def llm(handler, **kw):
    return kaggle.KaggleLLM("acme/model", api_key="k", base_url="https://proxy.test/models/openapi",
                            transport=httpx.MockTransport(handler), **kw)


def ask(client, **kw):
    async def go():
        try:
            return await client.chat([{"role": "user", "content": "hi"}], TOOLS, **kw)
        finally:
            await client.aclose()
    return asyncio.run(go())


def test_reply_is_parsed_with_cost_and_thinking():
    seen = []

    def handler(req):
        seen.append((str(req.url), json.loads(req.content)))
        return httpx.Response(200, json=reply("<think>\nblock first\n</think>\nok", args={"plan": "x"}))
    r = ask(llm(handler))
    url, body = seen[0]
    assert url == "https://proxy.test/models/openapi/chat/completions"
    assert set(body) == {"model", "messages", "max_tokens"} and body["max_tokens"] == 16384   # no native tools
    assert (r.content, r.reasoning) == ("ok", "block first")
    assert r.tool_calls[0].name == "end_turn" and r.tool_calls[0].arguments == {"plan": "x"}
    assert r.cost == pytest.approx(0.0015) and r.prompt_tokens == 100


def test_conversation_is_sent_as_text():
    out = kaggle.text_messages([
        {"role": "system", "content": "rules"}, {"role": "user", "content": "board"},
        {"role": "assistant", "content": '{"tool": "move", "arguments": {}}'},
        {"role": "tool", "tool_call_id": "1", "content": "moved"}, {"role": "user", "content": "hurry"}], TOOLS)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "user"]
    assert out[0]["content"].startswith("rules") and '"tool": "end_turn"' in out[0]["content"]
    assert out[3]["content"] == "TOOL RESULT:\nmoved\n\nhurry"


@pytest.mark.parametrize("text,content,expected", [
    ('Go.\n{"tool": "move", "arguments": {"x": 1}}', "Go.", [("move", {"x": 1})]),
    ('```json\n{"tool": "end_turn", "arguments": {"plan": "a {b} c"}}\n```', "", [("end_turn", {"plan": "a {b} c"})]),
    ('{"tool": "block"} then {"tool": "pass_ball", "arguments": {}}', "then", [("block", {}), ("pass_ball", {})]),
    ('Done. {"tool": "end_turn", "arguments": {"plan": "x"}\n</br>', "Done. </br>", [("end_turn", {"plan": "x"})]),
    ('{"tool": "end_turn", "arguments": {"plan": "x"}', "", [("end_turn", {"plan": "x"})]),
    ("I would {move} there", "I would {move} there", []),
    ('{"tool": "move", "arguments": {"x": ', '{"tool": "move", "arguments": {"x":', [])])
def test_text_calls(text, content, expected):
    rest, calls = kaggle.parse_text_calls(text)
    assert rest == content and [(c.name, c.arguments) for c in calls] == expected


def test_low_effort_is_not_asked_for_again_once_refused():
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        if "reasoning_effort" in bodies[-1]:
            return httpx.Response(400, json={"error": {"message": "reasoning_effort is not supported"}})
        return httpx.Response(200, json=reply())
    client = llm(handler)

    async def go():
        for _ in range(2):
            await client.chat([{"role": "user", "content": "hi"}], TOOLS, hurry=True)
        await client.aclose()
    asyncio.run(go())
    assert ["reasoning_effort" in b for b in bodies] == [True, False, False]
    assert all(b["max_tokens"] == 2048 for b in bodies)


@pytest.mark.parametrize("status,infra", [(401, True), (402, True), (403, True), (404, False), (429, True), (500, False)])
def test_our_failures_are_told_apart_from_the_models(status, infra):
    client = llm(lambda req: httpx.Response(status, json={"error": {"message": "no"}}), max_retries=0)
    with pytest.raises(LLMError) as e:
        ask(client)
    assert e.value.infra is infra and e.value.status == status


def test_deadline_cancels_a_slow_reply():
    async def handler(req):
        await asyncio.sleep(5)
        return httpx.Response(200, json=reply())
    t0 = time.time()
    with pytest.raises(LLMError) as e:
        ask(llm(handler), deadline=time.time() + 0.3)
    assert e.value.deadline and time.time() - t0 < 2


RANDOM = {"random": {"name": "Random", "provider": "random", "model": "random", "delay": 0}}


def test_short_games_play_the_given_turns_and_say_so(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    lines = []
    results = kaggle.play("rand/random", [(pool.SCRIPTED, "home"), (pool.SCRIPTED, "away")], turns_per_half=2,
                          log=lines.append, seats=RANDOM)
    assert [(r["home_model"], r["away_model"]) for r in results] == [("random", pool.SCRIPTED),
                                                                    (pool.SCRIPTED, "random")]
    assert len({r["seed"] for r in results}) == 1 and {r["turns_per_half"] for r in results} == {2}
    turns = [json.loads(line.split(": ", 1)[1])["turns"] for line in lines if line.startswith("  ")]
    assert len(turns) == 4 and all(0 < t <= 4 for t in turns)
    calls = kaggle.conversations(results[1]["match_id"])
    assert calls and "2 turns per half, 2 halves" in calls[0]["messages"][0]["content"]


def test_each_game_is_saved_as_a_replay_the_site_can_play(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    r, = kaggle.play("rand/random", [(pool.SCRIPTED, "home")], turns_per_half=2, log=lambda *_: None, seats=RANDOM)
    with zipfile.ZipFile(tmp_path / "replays" / f"{r['match_id']}.zip") as z:
        assert set(z.namelist()) == {"match.json", "frames.bin", "timeline.json", "events.jsonl",
                                     "transcript.jsonl.gz", "actions.json"}
        match, timeline = json.loads(z.read("match.json")), json.loads(z.read("timeline.json"))
        events = [json.loads(line) for line in z.read("events.jsonl").splitlines()]
        (tmp_path / "frames").mkdir()
        (tmp_path / "frames" / "copy.frames").write_bytes(z.read("frames.bin"))
    assert (match["home_name"], match["scored_side"], match["home_score"]) == ("Random", "home", r["home_score"])
    frames = storage.load_frames("copy")     # read back by the site's own loader
    assert len(frames) == match["frames"] == len(timeline) > 10
    assert json.loads(storage.frame_json(frames[-1]))["state"]["game_over"]
    assert {"system", "tool", "play"} <= {e["kind"] for e in events}


def test_opponent_is_found_by_its_short_name():
    available = {"openai/gpt-6.2-sol": 1, "anthropic/claude-haiku-5-5@default": 1}
    assert kaggle.find_model("gpt-6.2-sol", available) == "openai/gpt-6.2-sol"
    assert kaggle.find_model("claude-haiku-5-5", available) == "anthropic/claude-haiku-5-5@default"
    with pytest.raises(kaggle.KaggleRunError, match="not available"):
        kaggle.find_model("gpt-6", available)


def test_two_models_play_each_other_and_both_costs_are_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    real, asked = kaggle.KaggleLLM, []

    def handler(req):
        body = json.loads(req.content)
        asked.append(body["model"])
        name = "end_turn" if '"tool": "end_turn"' in body["messages"][0]["content"] else "reflect"
        return httpx.Response(200, json=reply(name=name, args={
            "plan": "hold", "prediction": "they run", "notes": "unchanged"}))
    monkeypatch.setattr(kaggle, "KaggleLLM", lambda model, **kw: real(
        model, api_key="k", base_url="https://proxy.test", transport=httpx.MockTransport(handler)))
    results = kaggle.play("acme/model", [("house", "home"), ("house", "away")], ["acme/house"], turns_per_half=1,
                          log=lambda *_: None)
    assert set(asked) == {"acme/model", "acme/house"}
    assert [r["home_model"] for r in results] == ["model", "house"]
    assert results[0]["away_cost"] + results[1]["home_cost"] == pytest.approx(0.0015 * asked.count("acme/house"))


def test_normal_games_are_unchanged():
    assert GameSession("t-rounds", "A", "B", seed=1).game.config.rounds == 8
    assert "8 turns per half, 2 halves" in system_prompt("M", DriverLimits(), "home")


def test_a_failed_game_is_not_scored(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    real = kaggle.KaggleLLM
    monkeypatch.setattr(kaggle, "KaggleLLM", lambda model, **kw: real(
        model, api_key="k", base_url="https://proxy.test", max_retries=0,
        transport=httpx.MockTransport(lambda req: httpx.Response(403, json={"error": {"message": "quota exhausted"}}))))
    with pytest.raises(kaggle.KaggleRunError, match="quota exhausted"):
        kaggle.play("acme/model", [(pool.SCRIPTED, "home")], turns_per_half=1, log=lambda *_: None)


def test_a_game_stops_when_the_opponent_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    real = kaggle.KaggleLLM
    monkeypatch.setattr(kaggle, "KaggleLLM", lambda model, **kw: real(
        model, api_key="k", base_url="https://proxy.test", max_retries=0,
        transport=httpx.MockTransport(lambda req: httpx.Response(404, json={"error": {"message": "no such model"}}))))
    lines = []
    with pytest.raises(kaggle.KaggleRunError, match="away_model_unavailable"):
        kaggle.play("rand/random", [("house", "home")], ["acme/house"], log=lines.append,
                    seats={"random": {**RANDOM["random"], "delay": 0.05}})
    assert sum("home: turn-" in line for line in lines) <= 2     # not the eight turns of a whole game
