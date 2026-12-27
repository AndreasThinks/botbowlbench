"""Community entries (bench/community.py): registration, the entry notebook, replay checks and verification."""
import ast
import json
import os
import re
import shutil
import zipfile

import pytest

from bench import kaggle
from bench import kaggle_pool as pool
from bench.driver import DriverLimits, system_prompt

MODEL = "acme/model"
OPPONENTS = [f"opp{i}" for i in range(1, 6)]


def seats():
    out = {"model": {"name": "model", "provider": "scripted", "model": MODEL}}
    for o in OPPONENTS:
        out[o] = {"name": o, "provider": "random", "model": f"acme/{o}"}
    return out


def test_strategy_notes_and_no_chat_are_in_the_prompt_only_when_asked():
    plain = system_prompt("M", DriverLimits(), "home")
    assert "STRATEGY NOTES" not in plain and "send_message (max 2 per turn)" in plain
    entry = system_prompt("M", DriverLimits(max_messages_per_turn=0), "home", strategy="Always blitz the carrier.")
    assert "YOUR COACH'S STRATEGY NOTES" in entry and "Always blitz the carrier." in entry
    assert "There is no chat with your opponent" in entry and "send_message" not in entry
    assert entry.index("Always blitz") < entry.index("HOW THIS WORKS")
    with pytest.raises(ValueError):
        system_prompt("M", DriverLimits(), "home", strategy="x" * 2001)


def test_league_seeds_are_unchanged_and_a_salt_changes_them():
    assert pool.seed("a", "b") == pool.seed("b", "a")
    assert pool.seed("a", "b", "s1") != pool.seed("a", "b") != pool.seed("a", "b", "s2")
    assert pool.entry_key("google/gemini-3.8-flash", "zone") == "gemini-3.8-flash+zone"


def read_zip(path):
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("match.json")), json.loads(z.read("actions.json"))


def test_replaying_the_recorded_actions_confirms_the_score(tmp_path, monkeypatch):
    from bench import replay_check
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    r, = kaggle.play(MODEL, [("opp1", "home")], turns_per_half=2, log=lambda *_: None, seats=seats())
    match, actions = read_zip(os.path.join(tmp_path, "replays", f"{r['match_id']}.zip"))
    got = replay_check.replay(actions, match["seed"], turns_per_half=2)
    assert (got["home_score"], got["away_score"]) == (match["home_score"], match["away_score"])
    assert got["actions"] == len(actions)
    with pytest.raises(replay_check.ReplayError, match="ran out"):
        replay_check.replay(actions[:-5], match["seed"], turns_per_half=2)
    with pytest.raises(replay_check.ReplayError, match="left over"):
        replay_check.replay(actions + [None], match["seed"], turns_per_half=2)


# ---- the whole flow, with Kaggle faked ---------------------------------------------------------------------
class FakeKaggle:
    """Kaggle's copies of an entrant's notebook versions: {version: (code cells, output dir)}. ``rerun`` is the output
    of a later run started with `kaggle benchmarks tasks run`, which has no version of its own."""

    def __init__(self):
        self.versions = {}
        self.rerun = None

    def add(self, cells, files_dir):
        self.versions[len(self.versions) + 1] = (cells, files_dir)

    def output(self, notebook, version, dest):
        if version is not None and version not in self.versions:
            return None
        files = self.versions[version or max(self.versions)][1] if version or not self.rerun else self.rerun
        shutil.copytree(files, dest, dirs_exist_ok=True)
        return [os.path.join(r, f) for r, _, fs in os.walk(dest) for f in fs]

    def code(self, notebook, version, dest):
        if version not in self.versions:
            return None
        return {"cells": [{"cell_type": "markdown", "source": ["# hi"]}]
                + [{"cell_type": "code", "source": [c]} for c in self.versions[version][0]]}


@pytest.fixture
def site(bench_env, monkeypatch, tmp_path):
    monkeypatch.setenv("COMMUNITY_ENTRIES", "1")
    monkeypatch.setitem(kaggle.SETTINGS, "turns_per_half", 1)     # quick games
    from bench.web import create_app
    return create_app(start_scheduler=False).test_client()


def register(c, name="zone-defence", **kw):
    r = c.post("/api/community/entries", json={"name": name, "kaggle_user": "Coach_1", "model": MODEL,
                                                "strategy": "Keep the ball carrier surrounded.", **kw})
    assert r.status_code == 200, r.json
    return r.json


def run_entry(tmp_path, entry, salt, name="run"):
    """Plays the entry's 10 games as its notebook would, and returns the output folder Kaggle would keep."""
    out = tmp_path / name
    os.environ["DATA_DIR"] = str(out / "botbowl-data")
    fixtures = [(o, s) for o in OPPONENTS for s in ("home", "away")]
    kaggle.play(MODEL, fixtures, log=lambda *_: None, seats=seats(),
                entry={"id": entry["id"], "strategy": entry["strategy"], "salt": salt})
    (out / "botbowl-bench-entry-run_id_Run_1_acme_model.run.json").write_text(json.dumps({
        "state": "BENCHMARK_TASK_RUN_STATE_COMPLETED", "modelVersion": {"slug": MODEL},
        "taskVersion": {"name": entry["task"]}}))
    return out


def notebook_cells(c, entry):
    from bench import community
    text = c.post(f"/api/community/entries/{entry['id']}/notebook", json={"token": entry["token"]}).data.decode()
    assert f'TOKEN = "{entry["token"]}"' in text and 'MODEL = "acme/model"' in text
    return community.code_cells(text)


def submit(c, entry):
    r = c.post(f"/api/community/entries/{entry['id']}/submit",
               json={"token": entry["token"], "notebook": "https://www.kaggle.com/code/coach_1/new-benchmark-task-1"})
    assert r.status_code == 200, r.json


def test_a_genuine_entry_is_verified_and_rated_apart(site, tmp_path, monkeypatch):
    from bench import community, kaggle_store
    c = site
    entry = register(c)
    data_dir = os.environ["DATA_DIR"]
    assert c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": "nope"}).status_code == 403
    salt = c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": entry["token"]}).json["salt"]
    fake = FakeKaggle()
    empty = tmp_path / "push-run"      # the run Kaggle makes on push, with its default model: stops at once
    empty.mkdir()
    fake.add(notebook_cells(c, entry), empty)
    fake.rerun = run_entry(tmp_path, entry, salt)       # then the entrant runs the same version with their model
    monkeypatch.setenv("DATA_DIR", data_dir)
    # Kaggle doesn't say which version that run used, so an edited one next to it is enough to turn it down
    edited = FakeKaggle()
    edited.add(["print('edited')"], empty)
    edited.add(notebook_cells(c, entry), empty)
    edited.rerun = fake.rerun
    submit(c, entry)
    result = community.verify(entry["id"], source=edited, league=set(OPPONENTS))
    assert [x["check"] for x in json.loads(result["checks"]) if not x["ok"]] == [
        "Notebook is the registered one, unchanged"]
    submit(c, entry)
    result = community.verify(entry["id"], source=fake, league=set(OPPONENTS))
    assert result["status"] == "verified", [x for x in json.loads(result["checks"]) if not x["ok"]]
    assert result["version"] == 1
    page = c.get(f"/api/community/entries/{entry['id']}").json
    assert page["strategy"] == entry["strategy"] and len(page["game_list"]) == 10
    assert page["rating"]["played"] == 10 and page["rating"]["gain"] is None    # acme/model isn't in the league
    assert c.get("/api/community").json["entries"][0]["id"] == "zone-defence"
    assert c.get("/api/kaggle/games").json["games"] == []            # not in the league's list or ratings
    assert kaggle_store.results() == [r for r in kaggle_store.results() if "+" not in r["home_model"] + r["away_model"]]
    gid = page["game_list"][0]["id"]
    assert b"Community entries" in c.get(f"/kaggle/{gid}").data
    for url in ["/community", f"/community/{entry['id']}"]:
        assert c.get(url).status_code == 200


def test_an_edited_notebook_is_rejected(site, tmp_path, monkeypatch):
    from bench import community
    c = site
    entry = register(c)
    data_dir = os.environ["DATA_DIR"]
    salt = c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": entry["token"]}).json["salt"]
    cells = notebook_cells(c, entry)
    cells[-2] = cells[-2].replace("run = ", "run = 1 or ")
    fake = FakeKaggle()
    fake.add(cells, run_entry(tmp_path, entry, salt))
    monkeypatch.setenv("DATA_DIR", data_dir)
    submit(c, entry)
    result = community.verify(entry["id"], source=fake, league=set(OPPONENTS))
    assert result["status"] == "rejected"
    failed = [x["check"] for x in json.loads(result["checks"]) if not x["ok"]]
    assert failed == ["Notebook is the registered one, unchanged"]


def test_only_the_first_salt_counts_and_edited_scores_fail_the_replay(site, tmp_path, monkeypatch):
    from bench import community
    c = site
    entry = register(c)
    data_dir = os.environ["DATA_DIR"]
    first = c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": entry["token"]}).json["salt"]
    second = c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": entry["token"]}).json
    assert second["n"] == 2
    fake = FakeKaggle()
    fake.add(notebook_cells(c, entry), run_entry(tmp_path, entry, second["salt"], "lucky"))
    monkeypatch.setenv("DATA_DIR", data_dir)
    submit(c, entry)
    result = community.verify(entry["id"], source=fake, league=set(OPPONENTS))
    assert result["status"] == "rejected" and "first salt" in result["reason"]

    # the first salt's run, with one score edited after the game
    out = run_entry(tmp_path, entry, first, "edited")
    path = next((out / "botbowl-data" / "replays").glob("*.zip"))
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    match = json.loads(parts["match.json"])
    match["home_score"] += 3
    parts["match.json"] = json.dumps(match).encode()
    with zipfile.ZipFile(path, "w") as z:
        for n, b in parts.items():
            z.writestr(n, b)
    fake.add(notebook_cells(c, entry), out)
    monkeypatch.setenv("DATA_DIR", data_dir)
    submit(c, entry)
    result = community.verify(entry["id"], source=fake, league=set(OPPONENTS))
    failed = [x["check"] for x in json.loads(result["checks"]) if not x["ok"]]
    assert result["status"] == "rejected" and any("score confirmed by replaying" in f for f in failed)


def test_registration_rules(site, monkeypatch):
    c = site
    bad = [{"name": "X"}, {"name": "ok-name", "strategy": "see https://example.com"},
           {"name": "ok-name", "model": "not a model"}, {"name": "ok-name", "strategy": "x" * 2001}]
    for b in bad:
        r = c.post("/api/community/entries", json={"kaggle_user": "coach", "model": MODEL, "strategy": "s", **b})
        assert r.status_code == 400, b
    register(c, "first-entry")
    assert c.post("/api/community/entries", json={"name": "first-entry", "kaggle_user": "coach", "model": MODEL,
                                                  "strategy": "s"}).json["error"] == "That entry name is taken."
    entry = c.get("/api/community/entries/first-entry").json
    assert entry["strategy"] is None and "token" not in entry      # notes stay private until verified
    r = c.post("/api/community/entries/first-entry/submit", json={"token": "x", "notebook": "coach_1/nb"})
    assert r.status_code == 403
    monkeypatch.delenv("COMMUNITY_ENTRIES")
    assert c.post("/api/community/entries", json={}).status_code == 403


def test_an_entry_model_sees_its_notes_and_no_chat_tool(tmp_path, monkeypatch):
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("openai")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    real, systems = kaggle.KaggleLLM, []

    def handler(req):
        body = json.loads(req.content)
        systems.append(body["messages"][0]["content"])
        text = json.dumps({"tool": "end_turn", "arguments": {"plan": "p", "prediction": "q", "notes": "n"}})
        return httpx.Response(200, json={"id": "g", "object": "chat.completion", "created": 1, "model": MODEL,
                                         "choices": [{"index": 0, "finish_reason": "stop",
                                                      "message": {"role": "assistant", "content": text}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
    monkeypatch.setattr(kaggle, "KaggleLLM", lambda model, **kw: real(
        model, api_key="k", base_url="https://proxy.test", transport=httpx.MockTransport(handler)))
    r, = kaggle.play(MODEL, [("opp1", "home")], turns_per_half=1, log=lambda *_: None,
                     seats={"opp1": seats()["opp1"]}, entry={"id": "zone", "strategy": "Cage the ball.", "salt": "s"})
    assert r["home_model"] == "model+zone" and r["seed"] == pool.seed("model+zone", "opp1", "s")
    assert systems and all("Cage the ball." in s and '"send_message"' not in s for s in systems)


# ---- bots and entrants' own models ---------------------------------------------------------------------------
EXAMPLE_BOT = open(os.path.join(os.path.dirname(__file__), "..", "..", "kaggle_task", "example_bot.py")).read()
as_root = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0 or os.uname().machine != "x86_64",
                             reason="confining a bot takes root on x86_64, as on Kaggle")


@pytest.fixture
def bots(monkeypatch):
    """Bots run confined where the tests run as root, and plainly elsewhere."""
    from bench import bot_sandbox
    real = bot_sandbox.BotProcess
    monkeypatch.setattr(bot_sandbox, "BotProcess",
                        lambda code, confined=True: real(code, confined and as_root.args[0] is False))
    return bot_sandbox


@as_root
@pytest.mark.parametrize("attack", [
    "socket.create_connection(('127.0.0.1', 80))",
    "socket.socket(socket.AF_INET6)",
    "open('/proc/%d/environ' % os.getppid(), 'rb').read()",
    "open('/proc/%d/mem' % os.getppid(), 'rb')",
    "os.kill(os.getppid(), 0)",
    "os.listdir(DATA)",
    "open(DATA + '/x', 'w')",
    "os.setuid(0)",
])
def test_a_bot_cannot_reach_the_harness(attack, tmp_path, monkeypatch):
    from bench.bot_sandbox import BotProcess
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MODEL_PROXY_API_KEY", "secret")
    os.chmod(tmp_path, 0o755)
    bot = BotProcess(f"import os, socket\nDATA = {str(tmp_path)!r}\ndef act(view):\n"
                     f"    if view['try']: {attack}\n    return dict(os.environ)")
    assert "PermissionError" in bot.exchange({"try": True}, 10)["failed"]
    assert "secret" not in json.dumps(bot.exchange({"try": False}, 10)["call"])
    bot.close()


@as_root
def test_nothing_a_bot_started_outlives_it(tmp_path, monkeypatch):
    from bench.bot_sandbox import BotProcess
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    bot = BotProcess("import os, time\ndef act(view):\n    pid = os.fork()\n    if not pid:\n        os.setsid()\n"
                     "        time.sleep(60)\n    return pid")
    pid = bot.exchange({}, 10)["call"]
    bot.close()
    for _ in range(50):
        try:
            state = open(f"/proc/{pid}/stat").read().split(")")[1].split()[0]
        except FileNotFoundError:
            return
        if state == "Z":
            return
        import time
        time.sleep(0.05)
    raise AssertionError("still running")


@pytest.mark.parametrize("code, says", [("def act(view):", "doesn't load"), ("x = 1", "no function act"),
                                        ("raise KeyError('no')\ndef act(v): pass", "KeyError")])
def test_a_broken_bot_stops_the_run_before_a_salt(code, says, bots, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    with pytest.raises(kaggle.KaggleRunError, match=says):
        kaggle.entry_seat("", code, "google/gemini-3.8-flash")


def test_a_crashing_or_hanging_bot_loses_turns_not_the_game(bots, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    code = ("import os\nn = 0\ndef act(view):\n    global n\n    n += 1\n    if n == 3: os._exit(1)\n"
            "    if n == 4:\n        while True: pass\n    if n % 2: raise ValueError('oops')\n    return 'nonsense'")
    r, = kaggle.play("", [("opp1", "home")], log=lambda *_: None, seats=seats(), turns_per_half=1, turn_time_limit=3,
                     last_chance_seconds=1, entry={"id": "bad-bot", "salt": "s", "seat": {
                         "provider": "bot", "code": code, "model": "bot"}})
    assert r["home_model"] == "bot+bad-bot"


def test_a_bot_asks_its_model_through_the_harness(bots, bench_env):
    from bench.bot_sandbox import BotLLM
    from bench.llm import LLMResponse
    import anyio

    class Model:
        async def chat(self, messages, tools, deadline=None, hurry=False):
            assert messages == [{"role": "user", "content": "which player?"}] and tools == []
            return LLMResponse(content="H3", raw_message={"content": "H3"}, prompt_tokens=5, cost=0.25)

        async def aclose(self):
            pass

    from bench.session import GameSession
    session = GameSession("ask", "a", "b", seed=1)

    class Seat:
        side, team, notes, decision = "home", session.game.state.home_team, "", object()
        is_pending = staticmethod(lambda: True)
    Seat.session = session
    bots.view = lambda *_: {}
    llm = BotLLM(Seat, "def act(view):\n    return {'tool': 'get_player', 'arguments': {'player_id': "
                       "ask('which player?')}}", model=Model())

    async def go():
        try:
            return await llm.chat([{}, {"content": "situation"}], [{"function": {"name": "move"}}])
        finally:
            await llm.aclose()
    r = anyio.run(go)
    assert r.tool_calls[0].arguments == {"player_id": "H3"} and r.cost == 0.25 and r.prompt_tokens == 5


def test_a_bot_entry_is_verified_and_shown_as_a_bot(site, bots, tmp_path, monkeypatch):
    from bench import community
    c = site
    entry = register(c, "my-bot", model="", strategy="", bot=EXAMPLE_BOT)
    assert entry["kind"] == "bot"
    data_dir = os.environ["DATA_DIR"]
    salt = c.post("/api/community/entries/my-bot/salt", json={"token": entry["token"]}).json["salt"]
    text = c.post("/api/community/entries/my-bot/notebook", json={"token": entry["token"]}).data.decode()
    scope = {}
    exec(community.code_cells(text)[0], scope)      # the constants cell gives back the very same code
    assert scope["BOT"] == EXAMPLE_BOT.strip() and scope["MODEL"] == ""
    out = tmp_path / "bot-run"
    os.environ["DATA_DIR"] = str(out / "botbowl-data")
    seat = kaggle.entry_seat("", scope["BOT"], "google/gemini-3.8-flash")
    kaggle.play("", [(o, s) for o in OPPONENTS for s in ("home", "away")], log=lambda *_: None, seats=seats(),
                entry={"id": "my-bot", "strategy": "", "salt": salt, "seat": seat})
    (out / "x.run.json").write_text(json.dumps({
        "state": "BENCHMARK_TASK_RUN_STATE_COMPLETED", "modelVersion": {"slug": "google/gemini-3.8-flash"},
        "taskVersion": {"name": "botbowl-my-bot"}}))
    monkeypatch.setenv("DATA_DIR", data_dir)
    fake = FakeKaggle()
    fake.add(community.code_cells(text), out)
    submit(c, entry)
    result = community.verify("my-bot", source=fake, league=set(OPPONENTS))
    assert result["status"] == "verified", [x for x in json.loads(result["checks"]) if not x["ok"]]
    row, = c.get("/api/community").json["entries"]
    assert row["kind"] == "bot" and row["model_key"] is None and row["gain"] is None
    page = c.get("/api/community/entries/my-bot").json
    assert page["bot"] == EXAMPLE_BOT.strip() and page["rating"]["played"] == 10
    # another bot's games don't pass for this one's
    from bench import db
    db.execute("UPDATE community_entries SET bot=?, status='checking' WHERE id='my-bot'", (EXAMPLE_BOT + "#",))
    result = community.verify("my-bot", source=fake, league=set(OPPONENTS))
    assert sum("registered bot" in x["check"] for x in json.loads(result["checks"]) if not x["ok"]) == 10


def test_registering_bots_and_own_models(site, monkeypatch):
    from bench import community, own_model
    c = site

    def tries(**kw):
        return c.post("/api/community/entries", json={"name": "abc", "kaggle_user": "coach", **kw})
    page = c.get("/community").data.decode()
    assert 'value="bot"' in page and 'value="own-model"' not in page
    assert "can't be entered yet" in tries(weights="me/m").json["error"]     # closed unless switched on
    monkeypatch.setenv("COMMUNITY_OWN_MODELS", "1")
    assert 'value="own-model"' in c.get("/community").data.decode()
    for bad in [{"bot": "def act(view"}, {"bot": "x = 1"}, {"bot": EXAMPLE_BOT, "strategy": "notes"},
                {"bot": "#" * 60_001}, {"weights": "me/m", "model": MODEL}, {}]:
        assert tries(**bad).status_code == 400, bad
    assert tries(bot=EXAMPLE_BOT, model=MODEL).json["kind"] == "bot+model"

    class Reply:
        ok, status_code = True, 200

        def __init__(self, *files, **info):
            self.info = {"sha": "a" * 40, "siblings": [{"rfilename": f, "size": s} for f, s in files], **info}

        def json(self):
            return self.info
    good = [("config.json", 1), ("model.safetensors", 2 ** 32)]
    pin = "hf:me/bowl-model@" + "a" * 40
    assert own_model.look_up("https://huggingface.co/me/bowl-model", get=lambda *_, **__: Reply(*good)) == pin
    for files, info in [(good, {"gated": "auto"}), ([("config.json", 1), ("pytorch_model.bin", 9)], {}),
                        ([("adapter_config.json", 1), ("adapter_model.safetensors", 9)], {}),
                        ([("config.json", 1), ("model.safetensors", 2 ** 36)], {})]:
        with pytest.raises(ValueError):
            own_model.look_up("me/bowl-model", get=lambda *_, **__: Reply(*files, **info))
    entry = community.register("tuned", "coach", "", "", weights="me/bowl-model", look_up=lambda _: pin)
    shown = community.public(entry)
    assert shown["kind"] == "own-model" and shown["model_link"].endswith("me/bowl-model/tree/" + "a" * 40)
    assert pool.entry_key(entry["model"], "tuned") == "bowl-model+tuned"
    monkeypatch.setattr(own_model, "gpus", lambda: 0)
    with pytest.raises(kaggle.KaggleRunError, match="GPU"):     # the run Kaggle makes on push has none
        kaggle.entry_seat(pin, "", "google/gemini-3.8-flash")


def test_the_run_with_kaggles_default_model_doesnt_break_the_task():
    from bench import kaggle
    # Kaggle's Task.run catches only an AssertionError; any other error leaves the pushed task unusable
    with pytest.raises(AssertionError, match="run the task with that model"):
        kaggle.entry_seat("anthropic/claude-haiku-5-5", "", "google/gemini-3.8-flash")
    assert issubclass(kaggle.WrongModel, kaggle.KaggleRunError)


def test_the_notebook_fits_kaggles_limits():
    from bench import community
    task = ast.parse(open(community.TEMPLATE).read())
    description, = [k.value.value for n in ast.walk(task) if isinstance(n, ast.keyword) for k in [n]
                    if k.arg == "description"]
    assert len(description) <= 255      # Kaggle refuses a longer one


def test_salted_seeds_are_too_wide_to_guess():
    from bench.session import rng_seed
    wide = pool.seed("a", "b", "salt")
    assert wide.bit_length() > 100 and len(rng_seed(wide)) == 4 and rng_seed(7) == 7


def test_an_unpublished_notebook_is_explained_and_can_be_sent_again(site):
    from bench import community
    c = site
    entry = register(c)
    c.post(f"/api/community/entries/{entry['id']}/salt", json={"token": entry["token"]})
    submit(c, entry)

    class Private:
        def output(self, *_):
            return community.KaggleSource._missing(ValueError("Cannot access kernel (Permission 'kernels.get' was denied)"))
    result = community.verify(entry["id"], source=Private(), league=set(OPPONENTS))
    assert result["status"] == "rejected" and "Publish the task" in result["reason"]
    submit(c, entry)        # accepted again
    assert community.KaggleSource._missing(ValueError("404 Client Error")) is None
    with pytest.raises(ValueError):
        community.KaggleSource._missing(ValueError("502 Server Error"))


def test_the_guide_covers_every_open_kind(site, monkeypatch):
    page = site.get("/community/guide").data.decode()
    assert "act(view)" in page and "botbowl-YOUR-ENTRY" in page and "Your own model" not in page
    monkeypatch.setenv("COMMUNITY_OWN_MODELS", "1")
    assert "Your own model" in site.get("/community/guide").data.decode()
    view = {"side", "my_turn", "decision", "score", "half", "turn", "rerolls", "score_x", "ball", "players", "legal",
            "moves", "setup_legal", "text", "last_result", "seconds_left"}
    assert all(f"<code>{k}</code>" in page for k in view)


def test_the_gpus_are_found_on_kaggles_benchmark_image(tmp_path, monkeypatch):
    """There, the driver is mounted but neither its tools nor its libraries are on any search path."""
    from bench import own_model
    for name in ("nvidia0", "nvidia1", "nvidiactl", "nvidia-uvm", "nvidia-uvm-tools", "null"):
        (tmp_path / name).touch()
    assert own_model.gpus(str(tmp_path)) == 2
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    monkeypatch.setenv("MODEL_PROXY_API_KEY", "secret")
    env = own_model._clean_env()
    assert env["LD_LIBRARY_PATH"] == "/usr/local/nvidia/lib64" and env["PATH"].endswith(":/opt/bin")
    assert "MODEL_PROXY_API_KEY" not in env


def test_each_entry_has_its_own_task_and_older_entries_keep_theirs(site, tmp_path):
    """A second version of a task that is public already would show the entry's token before its run."""
    import sqlite3

    from bench import community, db
    first, second = register(site), register(site, "cage")
    assert (first["task"], second["task"]) == ("botbowl-zone-defence", "botbowl-cage")
    assert '@kbench.task(name="botbowl-cage",' in second["notebook"]
    refused = site.post("/api/community/entries", json={"name": "bench", "kaggle_user": "Coach_1", "model": MODEL,
                                                         "strategy": "x"})
    assert refused.status_code == 400       # botbowl-bench is the main benchmark's task

    # an entry from before the column: its notebook must still come out as the site gave it out
    path = str(tmp_path / "old.db")
    with sqlite3.connect(path) as c:
        c.executescript(re.sub(r"\n    task TEXT.*", "", community.SCHEMA))
        c.execute("INSERT INTO community_entries(id, kaggle_user, strategy, ref, token, status, model, created_at) "
                  "VALUES('old', 'Coach_1', 'notes', 'abc', 't', 'registered', ?, 1)", (MODEL,))
    current = db._DB_PATH
    try:
        db.init(path)
        old = community.get("old")
        assert old["task"] == "botbowl-bench-entry" and '@kbench.task(name="botbowl-bench-entry",' in community.render(old)
    finally:
        db.init(current)
