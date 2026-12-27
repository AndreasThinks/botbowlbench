"""
Community entries: anyone can enter a Kaggle model with their own strategy notes, a model of their own (a fine-tune) or
a bot they wrote, run it on their own Kaggle quota, and have the result checked and listed here, apart from every other
rating. The kinds (:func:`kind`): "prompt", "own-model", "bot", and "bot+model" for a bot that asks a Kaggle model.

How an entry works (kaggle_task/community_entry.py is the notebook):

1. **Register** on the site: an entry name, the Kaggle account that will run it, and the model, notes or bot. The site
   gives back the notebook with those filled in, a secret token and the commit of this code to run.
2. **Run** it on Kaggle as a benchmark task, with that model (other models stop before playing). At the start of the
   run the notebook asks
   the site for a salt. Every request is logged, and the salt goes into the dice seed of every game, so nobody can
   know an entry's dice before its run, and only the first salt counts: a second run, or a test run, shows up.
3. **Publish** the task on Kaggle (its notebook becomes public) and give the site its address.
4. **Verification**, by the site alone, from Kaggle's own copies (never from an upload): the notebook version whose
   games used the first salt must be the registered notebook exactly, run by the registered account; its output must
   hold Kaggle's record of a completed run and one replay per game; every game must be between the entry and a
   league model, with the expected seed, harness commit, protocol, game length, no chat and the registered notes; and
   replaying every recorded action through the engine must reproduce the recorded score.

What this proves: the games were played by Kaggle's servers running our unchanged code and the registered notes, the
dice weren't known in advance, the scores weren't edited, and the run was the entry's first. What it can't prove:
that Kaggle served the model it names (we trust Kaggle's Model Proxy, as the league does), or that nobody practised
the entry beforehand on other dice, which is allowed. A model of the entrant's own is pinned to one commit of a public
repository, which the unchanged notebook downloads. A bot runs in that notebook in a process that can't reach the
engine, the dice, the results or the network (bench/bot_sandbox.py). This site stores bots as text and never runs them.

Entries and their games never reach the site's own ratings or the Kaggle league: games are stored with the Kaggle
replays (bench/kaggle_store.py) under ``community``, without a league ``pool`` row.
"""
import ast
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import traceback
import zipfile
from typing import Callable, Dict, List, Optional

from bench import db, kaggle_pool, kaggle_store, own_model, ratings, version
from bench.bot_sandbox import BOT_MAX_CHARS
from bench.driver import STRATEGY_MAX_CHARS

TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kaggle_task",
                        "community_entry.py")
RESERVED = {"guide", "bench"}         # entry names that are a page, or would give the main benchmark's task name
TEMPLATE_TASK = "botbowl-bench-entry"  # the task name in the template, and of every entry before each had its own
ENTRY_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,38}[a-z0-9])$")
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,40}/[A-Za-z0-9][A-Za-z0-9_.:@-]{0,80}$")
KAGGLE_USER_RE = re.compile(r"^[A-Za-z0-9_-]{1,50}$")
NOTEBOOK_RE = re.compile(r"^(?:https?://(?:www\.)?kaggle\.com/(?:code/)?)?([A-Za-z0-9_-]{1,50})/([A-Za-z0-9_-]{1,100})"
                         r"(?:/.*)?$")
LINK_RE = re.compile(r"https?://|www\.|\]\(", re.I)
GAMES = 2 * kaggle_pool.OPPONENTS     # each opponent home and away
REGISTRATIONS_PER_DAY = 3             # per Kaggle account
SITE_REGISTRATIONS_PER_DAY = 40       # in all, so a flood of made-up accounts can't fill the database
MAX_VERSIONS = 60                     # notebook versions looked at
TASK_TAG = "community"

SCHEMA = """
CREATE TABLE IF NOT EXISTS community_entries (
    id TEXT PRIMARY KEY,             -- the entry name, a slug
    kaggle_user TEXT NOT NULL,
    strategy TEXT NOT NULL,          -- a model's notes; empty for a bot
    bot TEXT NOT NULL DEFAULT '',    -- a bot's code
    ref TEXT NOT NULL,               -- commit of this code the notebook must run
    token TEXT NOT NULL,             -- secret: asks for salts and submits
    status TEXT NOT NULL,            -- registered | checking | verified | rejected | hidden
    notebook TEXT,                   -- owner/slug of the published task's notebook on Kaggle
    version INTEGER,                 -- the notebook version that counted
    task TEXT NOT NULL DEFAULT 'botbowl-bench-entry',  -- the entry's task on Kaggle
    model TEXT NOT NULL,             -- a Kaggle model (google/gemini-3.8-flash), hf:owner/name@commit, or empty
    checks TEXT,                     -- JSON list of {check, ok, detail}
    reason TEXT,                     -- why it was rejected, in plain words
    games TEXT,                      -- JSON list of the verified games' ids
    created_at REAL NOT NULL,
    submitted_at REAL,
    checked_at REAL
);
CREATE TABLE IF NOT EXISTS community_salts (
    entry_id TEXT NOT NULL REFERENCES community_entries(id),
    n INTEGER NOT NULL,              -- 1 = the only salt whose games can count
    salt TEXT NOT NULL,
    issued_at REAL NOT NULL,
    PRIMARY KEY (entry_id, n)
);
"""


class EntryError(ValueError):
    """A request about an entry that can't be accepted, with the reason in plain words."""


def enabled() -> bool:
    """Registration and submission are open (COMMUNITY_ENTRIES=1). Verified entries are listed either way."""
    return os.environ.get("COMMUNITY_ENTRIES", "").lower() in ("1", "true", "yes", "on")


def own_models_open() -> bool:
    """Entrants' own models can register too (COMMUNITY_OWN_MODELS=1). Off until one has played on Kaggle's GPUs."""
    return os.environ.get("COMMUNITY_OWN_MODELS", "").lower() in ("1", "true", "yes", "on")


def full_git_sha() -> str:
    """The whole commit id of the running code, which the notebook fetches."""
    for var in ("RAILWAY_GIT_COMMIT_SHA", "SOURCE_COMMIT", "GIT_COMMIT", "GITHUB_SHA"):
        if re.fullmatch(r"[0-9a-f]{40}", os.environ.get(var, "")):
            return os.environ[var]
    import subprocess

    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5,
                             cwd=os.path.dirname(os.path.abspath(__file__)))
        if out.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", out.stdout.strip()):
            return out.stdout.strip()
    except Exception:
        pass
    return "main"


# ---- the notebook ------------------------------------------------------------------------------------
def _literal(value: str) -> str:
    # JSON strings are valid Python string literals, whatever the text holds
    return json.dumps(value, ensure_ascii=False)


def render(entry: dict, template: Optional[str] = None) -> str:
    """The notebook for ``entry``: the template with the first code cell's constants filled in."""
    if template is None:
        with open(TEMPLATE, encoding="utf-8") as f:
            template = f.read()
    values = {"ENTRY": entry["id"], "MODEL": entry["model"], "TOKEN": entry["token"], "STRATEGY": entry["strategy"],
              "BOT": entry["bot"], "REF": entry["ref"]}
    for name, value in values.items():
        template, n = re.subn(rf"^{name} = .*$", lambda _m: f"{name} = {_literal(value)}", template, count=1,
                              flags=re.M)
        if n != 1:
            raise RuntimeError(f"the notebook template has no {name} line")
    old, new = f'@kbench.task(name="{TEMPLATE_TASK}"', f'@kbench.task(name="{entry["task"]}"'
    if template.count(old) != 1:
        raise RuntimeError("the notebook template has no task name")
    return template.replace(old, new)


def code_cells(py_source: str) -> List[str]:
    """The code cells of a ``# %%`` notebook, as Kaggle turns a pushed file into a notebook."""
    heads = re.findall(r"^# %%.*$", py_source, flags=re.M)
    parts = re.split(r"^# %%.*$", py_source, flags=re.M)[1:]
    return [p.strip() for h, p in zip(heads, parts) if "[markdown]" not in h]


def notebook_code_cells(ipynb: dict) -> List[str]:
    return ["".join(c.get("source") or "").strip() for c in ipynb.get("cells") or [] if c.get("cell_type") == "code"]


# ---- registration ----------------------------------------------------------------------------------
def kind(entry: dict) -> str:
    if entry["bot"]:
        return "bot+model" if entry["model"] else "bot"
    return "own-model" if entry["model"].startswith("hf:") else "prompt"


def public(entry: dict, with_strategy: Optional[bool] = None) -> dict:
    """What anyone may see of an entry: never its token. The notes show once the entry is verified (they are in
    the public notebook by then)."""
    if with_strategy is None:
        with_strategy = entry["status"] == "verified"
    out = {k: entry.get(k) for k in ("id", "kaggle_user", "status", "notebook", "version", "model", "reason",
                                     "created_at", "submitted_at", "checked_at", "ref", "task")}
    out["checks"] = json.loads(entry["checks"]) if entry.get("checks") else []
    out["games"] = json.loads(entry["games"]) if entry.get("games") else []
    out["kind"] = kind(entry)
    out["model_link"] = own_model.link(entry["model"])
    out["strategy"] = entry["strategy"] if with_strategy else None
    out["bot"] = entry["bot"] if with_strategy else None
    out["salts"] = db.row("SELECT COUNT(*) AS n FROM community_salts WHERE entry_id=?", (entry["id"],))["n"]
    return out


def get(entry_id: str) -> Optional[dict]:
    return db.row("SELECT * FROM community_entries WHERE id=?", (entry_id,))


def register(name: str, kaggle_user: str, model: str, strategy: str, bot: str = "", weights: str = "",
             look_up=own_model.look_up) -> dict:
    """A new entry: a Kaggle ``model`` with ``strategy`` notes, the entrant's own ``weights`` (a Hugging Face
    repository, with or without notes), or a ``bot`` (with or without a Kaggle model to ask). Returns the full row,
    token included: shown to the entrant once."""
    name = (name or "").strip().lower()
    model = (model or "").strip()
    kaggle_user = (kaggle_user or "").strip()
    strategy = (strategy or "").replace("\r\n", "\n").strip()
    if not ENTRY_RE.match(name):
        raise EntryError("The entry name must be 3 to 40 lowercase letters, digits or dashes, starting and ending "
                         "with a letter or digit.")
    if not KAGGLE_USER_RE.match(kaggle_user):
        raise EntryError("That isn't a Kaggle username (letters, digits, dashes and underscores).")
    bot, weights = (bot or "").replace("\r\n", "\n").strip(), (weights or "").strip()
    if bot and (weights or strategy):
        raise EntryError("A bot takes a Kaggle model to ask, or none: no strategy notes and no model of your own.")
    if weights and not own_models_open():
        raise EntryError("Models of your own can't be entered yet.")
    if weights and model:
        raise EntryError("Give either a Kaggle model or a model of your own, not both.")
    if not (weights or bot and not model) and not MODEL_RE.match(model):
        raise EntryError("Give the model as Kaggle names it, like google/gemini-3.8-flash (see `kaggle benchmarks "
                         "tasks models`).")
    if bot:
        _check_bot(bot)
    elif not strategy and not weights:
        raise EntryError("Write some strategy notes: they are what the entry is about.")
    if len(strategy) > STRATEGY_MAX_CHARS:
        raise EntryError(f"The strategy notes are {len(strategy)} characters long; the limit is {STRATEGY_MAX_CHARS}.")
    if LINK_RE.search(strategy):
        raise EntryError("The strategy notes can't contain links.")
    day = time.time() - 86400
    recent = db.row("SELECT COUNT(*) AS n FROM community_entries WHERE lower(kaggle_user)=lower(?) AND created_at>?",
                    (kaggle_user, day))["n"]
    if db.row("SELECT COUNT(*) AS n FROM community_entries WHERE created_at>?", (day,))["n"] \
            >= SITE_REGISTRATIONS_PER_DAY:
        raise EntryError("Too many entries were registered today; please try again tomorrow.")
    if recent >= REGISTRATIONS_PER_DAY:
        raise EntryError(f"That Kaggle account has registered {recent} entries in the last day; try again tomorrow.")
    if name in RESERVED or get(name):
        raise EntryError("That entry name is taken.")
    if weights:
        try:
            model = look_up(weights)
        except ValueError as e:
            raise EntryError(str(e))
    entry = {"id": name, "kaggle_user": kaggle_user, "model": model, "strategy": strategy, "bot": bot,
             # a task of its own keeps the notebook, and the token in it, private until the entrant publishes it: a
             # new version of a task that is public already would show the token before the run
             "task": f"botbowl-{name}", "ref": full_git_sha(), "token": secrets.token_hex(16),
             "status": "registered", "created_at": time.time()}
    try:
        db.execute("INSERT INTO community_entries(id, kaggle_user, model, strategy, bot, task, ref, token, status, "
                   "created_at) VALUES(:id, :kaggle_user, :model, :strategy, :bot, :task, :ref, :token, :status, "
                   ":created_at)", entry)
    except Exception as e:
        if "UNIQUE" in str(e) or "PRIMARY KEY" in str(e):
            raise EntryError("That entry name is taken.")
        raise
    return get(name)


def _check_bot(code: str):
    """Reads a bot's code, without running it."""
    if len(code) > BOT_MAX_CHARS:
        raise EntryError(f"The bot is {len(code)} characters long; the limit is {BOT_MAX_CHARS}.")
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
        where = f" on line {e.lineno}" if getattr(e, "lineno", None) else ""
        raise EntryError(f"The bot isn't valid Python{where}: {getattr(e, 'msg', None) or type(e).__name__}.")
    if not any(isinstance(n, ast.FunctionDef) and n.name == "act" for n in tree.body):
        raise EntryError("The bot needs a function act(view) that returns a tool call. Start from the example bot.")


def _authorised(entry_id: str, token: str) -> dict:
    import hmac

    entry = get(entry_id)
    if entry is None or not hmac.compare_digest(entry["token"], str(token or "")):
        raise PermissionError("unknown entry or wrong token")
    return entry


def issue_salt(entry_id: str, token: str) -> dict:
    """A salt for a run of the entry. Every call is counted; only the first salt's games can be verified."""
    entry = _authorised(entry_id, token)
    if entry["status"] not in ("registered", "rejected"):
        raise EntryError(f"this entry is {entry['status']}: it takes no more runs")
    with db.transaction() as c:
        n = c.execute("SELECT COUNT(*) FROM community_salts WHERE entry_id=?", (entry_id,)).fetchone()[0] + 1
        salt = secrets.token_hex(8)
        c.execute("INSERT INTO community_salts(entry_id, n, salt, issued_at) VALUES(?,?,?,?)",
                  (entry_id, n, salt, time.time()))
    return {"salt": salt, "n": n}


def salts(entry_id: str) -> List[dict]:
    return db.rows("SELECT n, salt, issued_at FROM community_salts WHERE entry_id=? ORDER BY n", (entry_id,))


def parse_notebook(ref: str) -> str:
    m = NOTEBOOK_RE.match((ref or "").strip())
    if not m:
        raise EntryError("Give the address of the task's notebook on Kaggle, like kaggle.com/code/<you>/<notebook> "
                         "or <you>/<notebook>.")
    return f"{m.group(1)}/{m.group(2)}"


def submit(entry_id: str, token: str, notebook: str) -> dict:
    """Record the published notebook and mark the entry for checking."""
    entry = _authorised(entry_id, token)
    ref = parse_notebook(notebook)
    if ref.split("/")[0].lower() != entry["kaggle_user"].lower():
        raise EntryError(f"That notebook belongs to {ref.split('/')[0]}, but the entry was registered for "
                         f"{entry['kaggle_user']}.")
    if entry["status"] in ("verified", "hidden"):
        raise EntryError(f"This entry is already {entry['status']}.")
    if entry["status"] == "checking":
        raise EntryError("This entry is being checked already.")
    db.execute("UPDATE community_entries SET notebook=?, status='checking', submitted_at=?, reason=NULL "
               "WHERE id=?", (ref, time.time(), entry_id))
    return get(entry_id)


# ---- fetching from Kaggle ----------------------------------------------------------------------------
class NotReadable(Exception):
    """Kaggle doesn't let this site read the notebook: it isn't published, or there is none by that name."""


class KaggleSource:
    """Reads a public notebook's code and output, one version at a time, straight from Kaggle's API."""

    def __init__(self):
        try:
            from kaggle.api.kaggle_api_extended import KaggleApi

            self.api = KaggleApi()
            self.api.authenticate()
        except SystemExit as e:     # how the package reports missing credentials
            raise RuntimeError("this server has no Kaggle credentials") from e

    @staticmethod
    def _missing(e: Exception) -> None:
        text = str(e)
        if "404" in text or "Not Found" in text:
            return None
        if "403" in text or "was denied" in text:
            raise NotReadable(text[:300])
        raise e

    def output(self, notebook: str, version: Optional[int], dest: str) -> Optional[List[str]]:
        """The files of one version's output, downloaded under ``dest``; None if there is no such version. Without a
        version, the output of the notebook's latest run. ``kaggle benchmarks tasks run`` runs a version again without
        making a new one, and Kaggle then keeps showing the version's own, first run under its number."""
        try:
            self.api.kernels_output(f"{notebook}/{version}" if version else notebook, dest, quiet=True, page_size=200)
        except Exception as e:
            return self._missing(e)
        return [os.path.join(r, f) for r, _, fs in os.walk(dest) for f in fs]

    def code(self, notebook: str, version: int, dest: str) -> Optional[dict]:
        """One version's notebook as JSON; None if there is no such version."""
        try:
            self.api.kernels_pull(f"{notebook}/{version}", dest, quiet=True)
        except Exception as e:
            return self._missing(e)
        for name in os.listdir(dest):
            if name.endswith(".ipynb"):
                with open(os.path.join(dest, name), encoding="utf-8") as f:
                    return json.load(f)
        return None


# ---- verification --------------------------------------------------------------------------------------
class Checks:
    def __init__(self):
        self.items: List[dict] = []

    def add(self, check: str, ok: bool, detail: str = "") -> bool:
        self.items.append({"check": check, "ok": bool(ok), "detail": detail})
        return bool(ok)

    @property
    def failed(self) -> List[dict]:
        return [c for c in self.items if not c["ok"]]


def _replays(files: List[str]) -> List[dict]:
    """The replay zips among a version's output files, read and checked as the Kaggle section reads them."""
    out = []
    for path in sorted(files):
        if not path.endswith(".zip") or os.sep + "replays" + os.sep not in path:
            continue
        with open(path, "rb") as f:
            data = f.read()
        r = kaggle_store._read(data)     # raises ReplayError for anything that isn't a replay
        try:
            with zipfile.ZipFile(path) as z:
                r["actions"] = json.loads(z.read("actions.json")) if "actions.json" in z.namelist() else None
        except (zipfile.BadZipFile, ValueError):
            r["actions"] = None
        r["data"] = data
        out.append(r)
    return out


def _run_record(files: List[str]) -> Optional[dict]:
    for path in files:
        if path.endswith(".run.json"):
            try:
                with open(path, encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                return None
    return None


def _check_game(checks: Checks, r: dict, entry: dict, salt: str, league: set) -> Optional[str]:
    """Checks one game of the counted run. Returns its opponent's pool name if every check passed."""
    from bench import replay_check

    m = r["match"]
    gid = m.get("match_id")
    c = m.get("community") or {}
    side = c.get("side")
    label = f"Game {gid}"
    ekey = kaggle_pool.entry_key(entry["model"], entry["id"])
    if not checks.add(f"{label}: played for this entry", c.get("entry") == entry["id"] and c.get("key") == ekey
                      and side in ("home", "away") and m.get("scored_side") == side,
                      f"entry {c.get('entry')!r} as {c.get('key')!r} on the {side} side"):
        return None
    other = "away" if side == "home" else "home"
    opponent = kaggle_pool.key(m.get(f"{other}_model") or kaggle_pool.SCRIPTED)
    ok = checks.add(f"{label}: opponent is one of our benchmark's models", opponent in league, opponent)
    ok &= checks.add(f"{label}: dice from the first salt", c.get("salt") == salt and
                     m.get("seed") == kaggle_pool.seed(ekey, opponent, salt), f"seed {m.get('seed')}")
    harness = (m.get("meta") or {}).get("harness") or {}
    ok &= checks.add(f"{label}: registered code and protocol",
                     str(m.get("git_sha")) == entry["ref"][:12] and harness.get("protocol_version") ==
                     version.PROTOCOL_VERSION, f"commit {m.get('git_sha')}, protocol {harness.get('protocol_version')}")
    settings = (m.get("meta") or {}).get("settings") or {}
    tph = kaggle_pool_turns()
    ok &= checks.add(f"{label}: the benchmark's game settings, no chat",
                     m.get("turns_per_half") == tph and settings.get("max_messages_per_turn") == 0
                     and str(settings.get("game_mode")) == "5" and settings.get("team") == "human",
                     f"{m.get('turns_per_half')} turns a half, chat {settings.get('max_messages_per_turn')}")
    seat = ((m.get("meta") or {}).get("models") or {}).get(side) or {}
    ok &= checks.add(f"{label}: registered {'bot' if entry['bot'] else 'strategy notes'}",
                     (seat.get("strategy") or "") == entry["strategy"] and seat.get("code_sha") == (
                         hashlib.sha256(entry["bot"].encode()).hexdigest() if entry["bot"] else None)
                     and seat.get("confined", True) is True)
    if entry["model"].startswith("hf:"):
        ok &= checks.add(f"{label}: registered model", seat.get("model") == entry["model"], str(seat.get("model")))
    ok &= checks.add(f"{label}: finished and scorable", bool(m.get("admissible")),
                     ", ".join((m.get("meta") or {}).get("inadmissible_reasons") or []))
    try:
        got = replay_check.replay(r["actions"], m.get("seed"), game_mode=str(settings.get("game_mode", 5)),
                                  team=settings.get("team", "human"), turns_per_half=m.get("turns_per_half"))
        same = (got["home_score"], got["away_score"]) == (m.get("home_score"), m.get("away_score"))
        ok &= checks.add(f"{label}: score confirmed by replaying {got['actions']} actions", same,
                         f"replayed {got['home_score']}-{got['away_score']}, recorded "
                         f"{m.get('home_score')}-{m.get('away_score')}")
    except Exception as e:      # replay_check.ReplayError, or anything a malformed record trips on
        ok &= checks.add(f"{label}: score confirmed by replaying its actions", False, str(e)[:300])
    return opponent if ok else None


def kaggle_pool_turns() -> int:
    from bench import kaggle

    return int(kaggle.SETTINGS["turns_per_half"])


def verify(entry_id: str, source=None, league: Optional[set] = None) -> dict:
    """Check a submitted entry against Kaggle's own copies of its notebook and output. Sets the entry verified (and
    imports its games) or rejected, with every check kept. Returns the entry."""
    entry = get(entry_id)
    if entry is None or not entry.get("notebook"):
        raise EntryError("no such submitted entry")
    checks = Checks()
    work = tempfile.mkdtemp(prefix="community-")
    games: List[dict] = []
    counted = run = None
    try:
        issued = salts(entry_id)
        if not checks.add("The run asked the site for a salt", bool(issued), f"{len(issued)} salts issued"):
            return _finish(entry, checks, "The notebook never asked the site for a salt, so no run can count.")
        first = issued[0]["salt"]
        source = source or KaggleSource()
        league = league if league is not None else league_models()
        # find the version whose games used the first salt; versions are numbered from 1
        misses, version_no, seen = 0, 0, []
        while misses < 3 and version_no < MAX_VERSIONS:
            version_no += 1
            dest = os.path.join(work, f"v{version_no}")
            os.makedirs(dest)
            files = source.output(entry["notebook"], version_no, dest)
            if files is None:
                misses += 1
                continue
            misses = 0
            replays = _replays(files)
            used = {((r["match"].get("community") or {}).get("salt")) for r in replays}
            seen.append({"version": version_no, "games": len(replays), "first_salt": first in used})
            if first in used and counted is None:
                counted, games, run = version_no, replays, _run_record(files)
        versions = [s["version"] for s in seen]
        checks.add("Notebook versions found on Kaggle", bool(seen),
                   f"versions {', '.join(map(str, versions)) or 'none'} of {entry['notebook']}")
        rerun = False
        if counted is None and versions:
            # the run was started with `kaggle benchmarks tasks run`, so it is no version's own (KaggleSource.output)
            dest = os.path.join(work, "latest")
            os.makedirs(dest)
            files = source.output(entry["notebook"], None, dest) or []
            replays = _replays(files)
            if first in {(r["match"].get("community") or {}).get("salt") for r in replays}:
                rerun, counted, games, run = True, max(versions), replays, _run_record(files)
        if counted is None:
            return _finish(entry, checks, "Neither a version of the notebook nor its latest run has games played with "
                                          "the entry's first salt. Has its run finished, and was it the last one?")
        gaps = [v for v in range(1, max(versions) + 1) if v not in versions]
        checks.add("No notebook versions missing", not gaps, f"missing: {gaps}" if gaps else "")
        checks.add("Counted run", True, f"{'latest run, ' if rerun else ''}version {counted}; "
                                        f"the site handed out {len(issued)} salt(s)")
        expected = code_cells(render(entry))
        same_code = True
        # Kaggle doesn't say which version a later run used, so then every version must be the registered notebook
        for v in versions if rerun else [counted]:
            code_dir = os.path.join(work, f"code{v}")
            os.makedirs(code_dir)
            nb = source.code(entry["notebook"], v, code_dir)
            same_code = same_code and nb is not None and notebook_code_cells(nb) == expected
        checks.add("Notebook is the registered one, unchanged", same_code,
                   "" if same_code else "its code cells differ from the notebook the site gave out")
        state = (run or {}).get("state")
        model = ((run or {}).get("modelVersion") or {}).get("slug")
        task = ((run or {}).get("taskVersion") or {}).get("name")
        checks.add("Kaggle recorded a completed run of the entry task",
                   state == "BENCHMARK_TASK_RUN_STATE_COMPLETED" and task == entry["task"],
                   f"{task}: {state}")
        if kind(entry) in ("prompt", "bot+model"):
            checks.add("Kaggle ran the registered model",
                       kaggle_pool.key(str(model or "")) == kaggle_pool.key(entry["model"]),
                       f"Kaggle says {model}, registered {entry['model']}")
        opponents = [_check_game(checks, r, entry, first, league) for r in games]
        played = sorted((o, (r["match"].get("community") or {}).get("side")) for o, r in zip(opponents, games) if o)
        distinct = {o for o, _ in played}
        checks.add(f"{GAMES} games: {kaggle_pool.OPPONENTS} benchmark opponents, each home and away",
                   len(games) == GAMES and len(distinct) == kaggle_pool.OPPONENTS and len(set(played)) == GAMES,
                   f"{len(games)} games against {len(distinct)} opponents")
        if checks.failed:
            return _finish(entry, checks, "Some checks failed: " + "; ".join(c["check"] for c in checks.failed[:4]))
        ids = []
        for r in games:
            s = kaggle_store.import_replay(r["data"], {"task": TASK_TAG, "community": entry_id,
                                                       "notebook": entry["notebook"], "version": counted})
            ids.append(s["id"])
        return _finish(entry, checks, None, version_no=counted, games=ids)
    except NotReadable:
        checks.add("Notebook can be read", False, f"Kaggle doesn't show {entry['notebook']} to this site")
        return _finish(entry, checks, "We can't read that notebook. Publish the task on Kaggle, check the notebook's "
                                      "address, and send it again. Your run still counts.")
    except Exception as e:
        traceback.print_exc()
        checks.add("Verification ran", False, f"{type(e).__name__}: {e}"[:300])
        return _finish(entry, checks, "The check couldn't finish. It will be retried.", retry=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _finish(entry: dict, checks: Checks, reason: Optional[str], version_no=None, games=None,
            retry: bool = False) -> dict:
    status = "checking" if retry else ("rejected" if reason else "verified")
    db.execute("UPDATE community_entries SET status=?, reason=?, checks=?, version=?, games=?, checked_at=? "
               "WHERE id=?", (status, reason, json.dumps(checks.items), version_no,
                              json.dumps(games) if games else None, time.time(), entry["id"]))
    return get(entry["id"])


def league_models() -> set:
    """The plain models of the Kaggle league (and the scripted bot): an entry's possible opponents."""
    names = {kaggle_pool.SCRIPTED}
    for r in kaggle_store.results():
        names.update((r["home_model"], r["away_model"]))
    return {n for n in names if "+" not in n}


# ---- ratings ----------------------------------------------------------------------------------------
def entry_rows() -> List[dict]:
    """The pool rows of every verified entry's games."""
    visible = {e["id"] for e in db.rows("SELECT id FROM community_entries WHERE status='verified'")}
    out = []
    for g in kaggle_store.list_games():
        if g.get("community") in visible and g.get("community_pool"):
            out.append(g["community_pool"])
    return out


def table() -> List[dict]:
    """Verified entries, best first: rating and 95% range in one fit with the league's games, their record, and the
    gain over the same model's own league rating (None when the model isn't in the league)."""
    league = kaggle_store.results()
    rows = entry_rows()
    if not rows:
        return []
    fitted = ratings.fit_ratings(league + rows)
    games = ratings.aggregate(rows)
    entries = {e["id"]: e for e in db.rows("SELECT * FROM community_entries WHERE status='verified'")}
    out = []
    for e in entries.values():
        ekey = kaggle_pool.entry_key(e["model"], e["id"])
        f, g = fitted.get(ekey), games.get(ekey)
        if f is None or g is None:
            continue
        # a fine-tune or a bot isn't compared with a league model that happens to share its name
        base = fitted.get(kaggle_pool.key(e["model"])) if kind(e) in ("prompt", "bot+model") else None
        cost = sum(r[f"{s}_cost"] for r in rows for s in ("home", "away")
                   if ekey in (r["home_model"], r["away_model"]))
        out.append({"id": e["id"], "kaggle_user": e["kaggle_user"], "model": e["model"], "kind": kind(e),
                    "model_key": ekey.split("+")[0] if e["model"] else None,
                    "model_link": own_model.link(e["model"]),
                    "elo": f["elo"], "lo": f["lo"], "hi": f["hi"],
                    "base_elo": base["elo"] if base else None,
                    "gain": round(f["elo"] - base["elo"], 1) if base else None,
                    "played": g["played"], "wins": g["wins"], "draws": g["draws"], "losses": g["losses"],
                    "cost": round(cost, 4), "checked_at": e["checked_at"]})
    out.sort(key=lambda r: -r["elo"])
    return out


# ---- background checking ------------------------------------------------------------------------------
class Checker:
    """Verifies submitted entries one at a time in a background thread. Entries whose check couldn't finish (Kaggle
    unreachable) are retried every ``retry_after`` seconds."""

    def __init__(self, verify_fn: Callable[[str], dict] = verify, retry_after: float = 900):
        self.verify_fn = verify_fn
        self.retry_after = retry_after
        self._wake = threading.Event()
        self.thread: Optional[threading.Thread] = None

    def start(self):
        self.thread = threading.Thread(target=self._loop, name="community-checker", daemon=True)
        self.thread.start()

    def wake(self):
        self._wake.set()

    def due(self) -> List[str]:
        cutoff = time.time() - self.retry_after
        return [r["id"] for r in db.rows(
            "SELECT id FROM community_entries WHERE status='checking' AND (checked_at IS NULL OR checked_at<? "
            "OR checked_at<submitted_at) ORDER BY submitted_at", (cutoff,))]

    def _loop(self):
        while True:
            try:
                for entry_id in self.due():
                    self.verify_fn(entry_id)
            except Exception:
                traceback.print_exc()
            self._wake.wait(60)
            self._wake.clear()


def configured() -> Dict[str, bool]:
    """Whether entries are open and whether this server can read Kaggle (for the page and the status line)."""
    has_kaggle = bool(os.environ.get("KAGGLE_API_TOKEN") or (os.environ.get("KAGGLE_USERNAME")
                                                               and os.environ.get("KAGGLE_KEY"))
                      or os.path.exists(os.path.expanduser("~/.kaggle/kaggle.json"))
                      or os.path.exists(os.path.expanduser("~/.kaggle/access_token")))
    return {"open": enabled(), "kaggle": has_kaggle, "own_models": own_models_open()}

