"""
The site's own Kaggle jobs, in a background thread:

- every half hour, import the games of finished runs of the Kaggle task that the site doesn't have yet, however the runs
  were started. The site rates them at once and the next Kaggle run reads them back (bench/kaggle_pool.py). Kaggle only
  hands out a run's files once the run has ended, so a run's games arrive together;
- every three hours, and only with ``KAGGLE_AUTO_ADD=on``, run a model Kaggle has started offering when the free quota
  allows: bench/kaggle_auto.py has the limits.

They run here because GitHub never started the scheduled workflows that did this first. They need the task owner's
``KAGGLE_API_TOKEN``. What they did last is kept in the data directory and shown on /kaggle.
"""
import json
import os
import tempfile
import threading
import time
import traceback
import zipfile
from typing import Dict, List, Optional

from bench import config, kaggle_auto, kaggle_store
from bench import kaggle_pool as pool

SYNC_EVERY = 30 * 60
MODELS_EVERY = 3 * 3600


def auto_add() -> bool:
    return os.environ.get("KAGGLE_AUTO_ADD", "").lower() in ("1", "true", "yes", "on")


class KaggleTask:
    """The benchmark's task on Kaggle, through the kaggle package."""

    def __init__(self):
        self.api = kaggle_auto.connect()

    def finished_runs(self) -> List[str]:
        with self.api.build_kaggle_client() as client:
            return [str(r.id) for r in self.api._fetch_task_runs(client, pool.TASK)
                    if r.state in self.api._TERMINAL_RUN_STATES]

    def download(self, run_id: str, path: str):
        """Write a finished run's output, a zip, to ``path``."""
        from kaggle.api.kaggle_api_extended import ApiDownloadBenchmarkTaskRunOutputRequest

        request = ApiDownloadBenchmarkTaskRunOutputRequest()
        request.run_id = int(run_id)
        with self.api.build_kaggle_client() as client:
            response = self.api.with_retry(
                client.benchmarks.benchmark_tasks_api_client.download_benchmark_task_run_output)(request)
            self.api.download_file(response, path, client.http_client(), quiet=True)

    def gather(self):
        return kaggle_auto.gather(api=self.api)

    def run(self, slug: str):
        """Start a run of one model. It is paid from the free quota."""
        from kaggle.api.kaggle_api_extended import ApiBatchScheduleBenchmarkTaskRunsRequest

        request = ApiBatchScheduleBenchmarkTaskRunsRequest()
        request.task_slugs = [self.api._make_task_slug(pool.TASK)]
        request.model_version_slugs = [slug]
        with self.api.build_kaggle_client() as client:
            # no retry: a request that timed out may still have started the run
            response = client.benchmarks.benchmark_tasks_api_client.batch_schedule_benchmark_task_runs(request)
        for r in response.results:
            if not r.run_scheduled:
                raise RuntimeError(f"Kaggle didn't start {slug}: {r.run_skipped_reason}")


def import_run(path: str, run_id: str, there: set) -> List[str]:
    """Import the replays in a run's output zip that aren't on the site (``there``). Returns the new game ids."""
    new = []
    with zipfile.ZipFile(path) as z:
        for name in sorted(z.namelist()):
            folder, base = os.path.split(name)
            if not base.endswith(".zip") or os.path.basename(folder) != "replays" or base[:-len(".zip")] in there:
                continue
            try:
                new.append(kaggle_store.import_replay(z.read(name), {"task": pool.TASK, "run": run_id})["id"])
            except kaggle_store.ReplayError as e:    # it won't read any better next time
                print(f"[kaggle] run {run_id}: {base} left out: {e}", flush=True)
    return new


class Jobs:
    def __init__(self, connect=KaggleTask, clock=time.time):
        self.connect = connect
        self.clock = clock
        self.thread: Optional[threading.Thread] = None

    # ---- what was done last, kept across restarts ----
    @staticmethod
    def _path() -> str:
        return os.path.join(config.data_dir(), "kaggle_jobs.json")

    def state(self) -> dict:
        try:
            with open(self._path()) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save(self, **changes):
        state = {**self.state(), **changes}
        path = self._path()
        with open(path + ".tmp", "w") as f:
            json.dump(state, f)
        os.replace(path + ".tmp", path)

    def status(self) -> Dict:
        """For the Kaggle page. Errors are only named here; the log has the details."""
        s = self.state()
        return {"checked_at": s.get("checked_at"), "ok": not s.get("error"), "auto_add": auto_add(),
                "models": s.get("models") if auto_add() else None}

    # ---- the jobs ----
    def sync(self, task) -> List[str]:
        """Import the new games of finished runs. A run that can't be read doesn't hold up the others, but it fails
        the check, so no model is started before every game is in."""
        done = set(self.state().get("runs", []))
        there = {g["id"] for g in kaggle_store.list_games()}
        new, failed = [], []
        for run_id in task.finished_runs():
            if run_id in done:
                continue
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    path = os.path.join(tmp, "run.zip")
                    task.download(run_id, path)
                    games = import_run(path, run_id, there)
            except Exception as e:
                traceback.print_exc()
                failed.append(f"run {run_id}: {type(e).__name__}")
                continue
            done.add(run_id)
            self._save(runs=sorted(done))
            new += games
            print(f"[kaggle] run {run_id}: {len(games)} new games", flush=True)
        if failed:
            raise RuntimeError("; ".join(failed))
        return new

    def add_model(self, task) -> dict:
        """One decision of bench/kaggle_auto.py, carried out."""
        now = self.clock()
        self._save(models_checked_at=now)     # first, so that a failure or restart waits its turn too
        offered, runs, quota = task.gather()
        with open(kaggle_auto.MODELS_FILE) as f:
            listed = json.load(f)
        results = [r for r in kaggle_store.results() if r["turns_per_half"] == 4]
        d = kaggle_auto.decide(offered, results, runs, quota, listed)
        print("[kaggle] new models: " + " ".join(kaggle_auto.summary(d, quota).split()), flush=True)
        if d["action"] == "run":
            task.run(d["slug"])
        self._save(models={**{k: d[k] for k in ("action", "model", "reason", "notes")}, "at": now})
        return d

    def check(self):
        try:
            task = self.connect()
            self.sync(task)
            if auto_add() and self.clock() - self.state().get("models_checked_at", 0) >= MODELS_EVERY:
                self.add_model(task)
            error = None
        except (Exception, SystemExit) as e:    # the kaggle package exits when it has no credentials
            traceback.print_exc()
            error = f"{type(e).__name__}: {e}"[:300]
        self._save(checked_at=self.clock(), error=error)

    def start(self):
        self.thread = threading.Thread(target=self._loop, name="kaggle-jobs", daemon=True)
        self.thread.start()

    def _loop(self):
        time.sleep(60)      # let the site come up first
        while True:
            try:
                self.check()
            except Exception:       # e.g. a full disk
                traceback.print_exc()
            time.sleep(SYNC_EVERY)
