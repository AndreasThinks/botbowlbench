"""The Kaggle Community Benchmark adapter (bench/kaggle.py), against a fake Model Proxy."""
import asyncio
import json
import time
import zipfile

import httpx
import pytest

pytest.importorskip("openai")

from bench import kaggle, storage  # noqa: E402
from bench.driver import DriverLimits, system_prompt  # noqa: E402
from bench.llm import LLMError  # noqa: E402
from bench.session import GameSession  # noqa: E402

TOOLS = [{"type": "function", "function": {"name": "end_turn", "description": "", "parameters": {"type": "object"}}}]


def reply(content="", name="end_turn", args=None, finish="tool_calls", extra=None):
    call = {"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args or {})},
            **(extra or {})}
    return {"id": "g1", "object": "chat.completion", "created": 1, "model": "acme/model", "choices": [
        {"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": content,
                                                          "tool_calls": [call]}}],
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


def test_reply_is_parsed_with_cost_thinking_and_provider_extras():
    seen = []

    def handler(req):
        seen.append((str(req.url), json.loads(req.content)))
        return httpx.Response(200, json=reply("<think>\nblock first\n</think>\nok", args={"plan": "x"},
                                              extra={"extra_content": {"google": {"thought_signature": "abc"}}}))
    r = ask(llm(handler))
    url, body = seen[0]
    assert url == "https://proxy.test/models/openapi/chat/completions"
    assert body["tool_choice"] == "required" and body["max_tokens"] == 16384 and "reasoning_effort" not in body
    assert (r.content, r.reasoning) == ("ok", "block first")
    assert r.tool_calls[0].name == "end_turn" and r.tool_calls[0].arguments == {"plan": "x"}
    assert r.cost == pytest.approx(0.0015) and r.prompt_tokens == 100
    # Gemini rejects the next request unless its thought signature comes back
    assert r.raw_message["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "abc"


def test_claude_is_not_forced_to_call_tools():
    client = kaggle.KaggleLLM("anthropic/claude-haiku-5-5", api_key="k", base_url="https://proxy.test")
    assert client._request([], TOOLS, hurry=False)["tool_choice"] == "auto"


def test_refused_options_are_dropped_and_not_sent_again():
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body)
        if "tool_choice" in body:
            return httpx.Response(400, json={"error": {"message": "tool_choice is not supported"}})
        return httpx.Response(200, json=reply())
    client = llm(handler)

    async def go():
        for _ in range(2):
            await client.chat([{"role": "user", "content": "hi"}], TOOLS, hurry=True)
        await client.aclose()
    asyncio.run(go())
    assert ["tool_choice" in b for b in bodies] == [True, False, False]
    assert all(b["reasoning_effort"] == "low" and b["max_tokens"] == 2048 for b in bodies)
    assert client.tool_choice == "auto"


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


def test_short_games_play_the_given_turns_and_say_so(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    results = kaggle.play("rand/om", games=2, seed=5, turns_per_half=2, log=lambda *_: None,
                          player={"name": "Random", "provider": "random"})
    assert [r["side"] for r in results] == ["home", "away"] and len({r["seed"] for r in results}) == 1
    assert all(0 < r["turns"] <= 4 for r in results)
    assert isinstance(kaggle.score(results), float)     # Kaggle checks the task's return type
    assert kaggle.score(results) == sum(r["margin"] for r in results) / 2
    calls = kaggle.conversations(results[1]["match_id"])
    assert calls and "2 turns per half, 2 halves" in calls[0]["messages"][0]["content"]
    assert sum(len(c["steps"]) for c in calls) == results[1]["llm_calls"]


def test_each_game_is_saved_as_a_replay_the_site_can_play(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    r, = kaggle.play("rand/om", games=1, turns_per_half=2, log=lambda *_: None,
                     player={"name": "Random", "provider": "random"})
    with zipfile.ZipFile(tmp_path / "replays" / f"{r['match_id']}.zip") as z:
        assert set(z.namelist()) == {"match.json", "frames.bin", "timeline.json", "events.jsonl", "transcript.jsonl.gz"}
        match, timeline = json.loads(z.read("match.json")), json.loads(z.read("timeline.json"))
        events = [json.loads(line) for line in z.read("events.jsonl").splitlines()]
        (tmp_path / "frames").mkdir()
        (tmp_path / "frames" / "copy.frames").write_bytes(z.read("frames.bin"))
    assert (match["home_name"], match["scored_side"], match["home_score"]) == ("Random", "home", r["scored"])
    frames = storage.load_frames("copy")     # read back by the site's own loader
    assert len(frames) == match["frames"] == len(timeline) > 10
    assert json.loads(storage.frame_json(frames[-1]))["state"]["game_over"]
    assert {"system", "tool", "play"} <= {e["kind"] for e in events}


def test_house_model_is_found_by_its_short_name():
    available = {"openai/gpt-6.2-sol": 1, "anthropic/claude-haiku-5-5@default": 1}
    assert kaggle.find_model("gpt-6.2-sol", available) == "openai/gpt-6.2-sol"
    assert kaggle.find_model("claude-haiku-5-5", available) == "anthropic/claude-haiku-5-5@default"
    with pytest.raises(kaggle.KaggleRunError, match="not available"):
        kaggle.find_model("gpt-6", available)


def test_house_model_plays_the_other_side_and_its_cost_is_counted(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    real, asked = kaggle.KaggleLLM, []

    def handler(req):
        body = json.loads(req.content)
        asked.append(body["model"])
        names = [t["function"]["name"] for t in body["tools"]]
        return httpx.Response(200, json=reply(name="end_turn" if "end_turn" in names else names[0], args={
            "plan": "hold", "prediction": "they run", "notes": "unchanged"}))
    monkeypatch.setattr(kaggle, "KaggleLLM", lambda model, **kw: real(
        model, api_key="k", base_url="https://proxy.test", transport=httpx.MockTransport(handler)))
    results = kaggle.play("acme/model", games=2, turns_per_half=1, log=lambda *_: None, house="acme/house")
    assert set(asked) == {"acme/model", "acme/house"}
    assert all(r["cost"] > 0 and r["opponent_cost"] > 0 for r in results)
    assert kaggle.summary(results)["opponent_cost_usd"] == pytest.approx(0.0015 * asked.count("acme/house"))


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
        kaggle.play("acme/model", games=1, turns_per_half=1, log=lambda *_: None)
