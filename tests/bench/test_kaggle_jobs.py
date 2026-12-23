"""The site's own Kaggle jobs (bench/kaggle_jobs.py): fetching finished runs' games and adding new models."""
import json
import zipfile

import pytest

from bench import kaggle_auto, kaggle_jobs, kaggle_store


class FakeTask:
    def __init__(self, runs):
        self.runs = runs            # run id -> list of game ids, or an exception
        self.downloads, self.started = [], []
        self.run_error = None

    def finished_runs(self):
        return list(self.runs)

    def download(self, run_id, path):
        self.downloads.append(run_id)
        if isinstance(self.runs[run_id], Exception):
            raise self.runs[run_id]
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("results.json", "{}")
            for gid in self.runs[run_id]:
                z.writestr(f"botbowl-data/replays/{gid}.zip", gid)

    def gather(self):
        return ["acme-9-default"], [], {"daily": 10.0, "monthly": 90.0}

    def run(self, slug):
        self.started.append(slug)
        if self.run_error:
            raise self.run_error


@pytest.fixture
def site(monkeypatch, tmp_path):
    """The store's import and listing, without real replays."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("KAGGLE_AUTO_ADD", raising=False)
    games = {}

    def import_replay(data, extra):
        gid = data.decode()
        if gid.startswith("bad"):
            raise kaggle_store.ReplayError("unreadable")
        games[gid] = extra
        return {"id": gid}

    monkeypatch.setattr(kaggle_store, "import_replay", import_replay)
    monkeypatch.setattr(kaggle_store, "list_games", lambda: [{"id": g} for g in games])
    return games


def jobs(task, now=1e9):
    clock = [now]
    j = kaggle_jobs.Jobs(connect=lambda: task, clock=lambda: clock[0])
    j.now = clock
    return j


def test_new_games_are_imported_once_and_runs_read_once(site):
    site["old"] = {"run": "0"}
    task = FakeTask({"1": ["old", "g1"], "2": ["g2", "bad"]})
    j = jobs(task)
    j.check()
    assert site["g1"] == {"task": "botbowl-bench", "run": "1"} and "g2" in site and site["old"] == {"run": "0"}
    task.runs["3"] = ["g3"]
    jobs(task).check()      # another process: what was read is remembered
    assert task.downloads == ["1", "2", "3"] and "g3" in site
    assert j.status() == {"checked_at": 1e9, "ok": True, "auto_add": False, "models": None}
    assert not task.started


def test_a_run_that_cant_be_read_is_retried_and_holds_back_new_models(site, monkeypatch):
    monkeypatch.setenv("KAGGLE_AUTO_ADD", "on")
    task = FakeTask({"1": OSError("no network"), "2": ["g2"]})
    j = jobs(task)
    j.check()
    assert "g2" in site and not j.status()["ok"] and not task.started
    assert "no network" not in json.dumps(j.status())
    task.runs["1"] = ["g1"]
    j.check()
    assert "g1" in site and j.status()["ok"] and task.started == ["acme-9-default"]


def test_new_models_are_looked_for_every_three_hours(site, monkeypatch):
    monkeypatch.setenv("KAGGLE_AUTO_ADD", "on")
    task = FakeTask({})
    j = jobs(task)
    j.check()
    assert task.started == ["acme-9-default"]
    assert (j.status()["models"]["action"], j.status()["models"]["model"]) == ("run", "acme-9")
    j.now[0] += 1800
    j.check()
    assert len(task.started) == 1
    j.now[0] += kaggle_jobs.MODELS_EVERY
    j.check()
    assert len(task.started) == 2


def test_a_start_that_failed_is_not_repeated_at_once(site, monkeypatch):
    monkeypatch.setenv("KAGGLE_AUTO_ADD", "on")
    task = FakeTask({})
    task.run_error = TimeoutError()     # Kaggle may have started it all the same
    j = jobs(task)
    j.check()
    j.now[0] += 1800
    j.check()
    assert len(task.started) == 1


def test_waiting_starts_nothing(site, monkeypatch):
    monkeypatch.setenv("KAGGLE_AUTO_ADD", "on")
    monkeypatch.setattr(kaggle_auto, "decide", lambda *a: {"action": "wait", "model": None, "slug": None,
                                                           "reason": "no new models on Kaggle", "notes": []})
    task = FakeTask({})
    j = jobs(task)
    j.check()
    assert not task.started and j.status()["models"]["reason"] == "no new models on Kaggle"


def test_missing_credentials_dont_stop_the_site(site):
    def connect():
        raise SystemExit(1)
    j = kaggle_jobs.Jobs(connect=connect)
    j.check()
    assert not j.status()["ok"]


def test_status_page(bench_env):
    from bench.web import create_app
    c = create_app(start_scheduler=False).test_client()
    assert c.get("/api/kaggle/status").json == {"checked_at": None, "ok": True, "auto_add": False, "models": None}
