"""
Adds models that Kaggle starts offering to the benchmark, within the free quota (.github/workflows/kaggle-auto.yml).

Each check makes one decision: run one model, or wait. A new model plays its usual 10 games (bench/kaggle_pool.py).
A run can't be told to stop at a budget, so the limits are on when one may start:

- one run at a time on the task, and none while a finished run's games may still be on their way to the site;
- only on a fresh daily quota (``MIN_DAILY`` left), so that a run spends at most one day's quota and a run started by
  hand that day comes first, and never below ``MIN_MONTHLY`` left for the month;
- at most ``MAX_NEW_PER_MONTH`` new models a calendar month (UTC);
- a model whose run stopped short (usually the daily quota) is finished on the following days before a new one starts,
  unless its stored games show the whole set would cost more than ``MAX_MODEL_USD``: it is then parked for a person.
- a model whose runs keep failing is parked too. One that Kaggle refuses at once (its proxy may not serve a model it
  lists) costs nothing, so it gets a try a day for ``MAX_QUICK_FAILS`` days, and holds nothing else up meanwhile.

Models offered before the workflow existed are listed in ``kaggle_task/models.json`` as ``known`` and left alone, until
a person runs one on Kaggle: it is then finished like any other. Models in ``skip`` are never run. Limits
read with ``_env`` below can be changed by an environment variable of the same name.
"""
import datetime as dt
import json
import os
import sys
from typing import Dict, List, Optional

from bench import kaggle_pool as pool

MODELS_FILE = os.path.join(os.path.dirname(pool.RESULTS), "models.json")


def _env(name: str, default: float) -> float:
    return float(os.environ.get(name) or default)


MAX_NEW_PER_MONTH = int(_env("MAX_NEW_PER_MONTH", 4))
MIN_DAILY = _env("MIN_DAILY", 9.0)          # of $10: the day's quota is (nearly) untouched
MIN_MONTHLY = _env("MIN_MONTHLY", 20.0)     # of $100: kept for runs started by hand
MAX_MODEL_USD = _env("MAX_MODEL_USD", 25.0)  # a model's 10 games, both sides
SYNC_MINUTES = _env("SYNC_MINUTES", 10)     # the workflow uploads finished runs' games just before each check
MAX_FAILED_RUNS = 2                         # that added no game, before a model is parked
QUICK_FAIL = dt.timedelta(minutes=5)        # a run that fails this soon has cost next to nothing
MAX_QUICK_FAILS = 7
RETRY_AFTER = dt.timedelta(hours=20)


def cost_estimate(model: str, results: List[dict], todo) -> Optional[float]:
    """What all of ``model``'s games cost, both sides: those stored plus those in ``todo`` at the average cost of each
    side. None before it has a game with a cost."""
    def side_costs(m):
        return [r[f"{s}_cost"] for r in results for s in ("home", "away")
                if r[f"{s}_model"] == m and r.get(f"{s}_cost") is not None]

    mine = [r for r in results if model in (r["home_model"], r["away_model"])]
    own = side_costs(model)
    if not own or not any(own):
        return None
    avg = lambda xs, fallback: sum(xs) / len(xs) if xs else fallback    # noqa: E731
    spent = sum((r.get("home_cost") or 0) + (r.get("away_cost") or 0) for r in mine)
    return round(spent + sum(avg(own, 0) + avg(side_costs(o), avg(own, 0)) for o, _ in todo), 2)


def decide(offered: List[str], results: List[dict], runs: List[dict], quota: Dict[str, float],
           listed: dict, now: Optional[dt.datetime] = None) -> dict:
    """What to do now. ``offered`` are Kaggle's model slugs, ``runs`` the task's runs as {model, state ('running',
    'completed' or 'errored'), ended (datetime or None)}, ``quota`` the dollars left {daily, monthly}, ``listed`` the
    models file. Runs may carry ``started`` (datetime). Returns {action: run|wait|park, model, slug, reason, notes}."""
    now = now or dt.datetime.now(dt.timezone.utc)
    slugs = {pool.key(s): s for s in offered}
    members = {m for r in results for m in (r["home_model"], r["away_model"])}
    known = set(listed.get("known", []))
    by_hand = known & (members | {pool.key(r["model"]) for r in runs})      # known, but a person has run it
    left_alone = (known - by_hand) | set(listed.get("skip", [])) | set(pool.SEEDS)
    notes = []

    def out(action, reason, model=None):
        return {"action": action, "model": model, "slug": slugs.get(model), "reason": reason, "notes": notes}

    if any(r["state"] == "running" for r in runs):
        return out("wait", "a run is in progress on the task")
    ended = [r["ended"] for r in runs if r.get("ended")]
    if ended and now - max(ended) < dt.timedelta(minutes=SYNC_MINUTES):
        return out("wait", "a run ended recently and its games may not be on the site yet")

    def failures(model):
        """Failed runs of ``model`` that started after its last stored game, so added none. A run cut short by the
        quota after some games doesn't count."""
        last = max((r.get("finished_at") or 0 for r in results if model in (r["home_model"], r["away_model"])),
                   default=0)
        return [r for r in runs if r["state"] == "errored" and pool.key(r["model"]) == model
                and (r.get("started") is None or r["started"].timestamp() > last)]

    def health(model):
        """'ok', 'failed' (needs a person) or 'resting' (Kaggle refused it at once, try again later)."""
        failed = failures(model)
        quick = [r for r in failed if r.get("started") and r.get("ended") and r["ended"] - r["started"] <= QUICK_FAIL]
        if len(failed) - len(quick) >= MAX_FAILED_RUNS or len(quick) >= MAX_QUICK_FAILS:
            return "failed"
        if quick and now - max(r["ended"] for r in quick) < RETRY_AFTER:
            notes.append(f"{model}: Kaggle refused its last run at once, to be tried again a day later")
            return "resting"
        return "ok"

    # newcomers already started come first, so that each one finishes its set
    started = sorted(m for m in members - left_alone if m in slugs)
    for model in started:
        todo = pool.fixtures(model, results, offered)
        if not todo:
            continue
        estimate = cost_estimate(model, results, todo)
        if estimate is not None and estimate > MAX_MODEL_USD:
            return out("park", f"its {len(todo)} remaining games would bring its total to about ${estimate:.2f}, "
                               f"over the ${MAX_MODEL_USD:.0f} limit", model)
        state = health(model)
        if state == "failed":
            return out("park", f"{len(failures(model))} of its runs failed without adding a game", model)
        if state == "resting":
            continue
        return _if_quota(out, quota, model, f"finishing its games ({len(todo)} left"
                         + (f", about ${estimate:.2f} in all)" if estimate is not None else ")"))

    this_month = {m for m in members - left_alone - by_hand
                  if min((r.get("finished_at") or 0) for r in results if m in (r["home_model"], r["away_model"]))
                  >= now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()}
    new = [m for m in slugs if m not in left_alone and m not in members]
    states = {m: health(m) for m in new}
    for model in [m for m in new if states[m] == "failed"]:
        notes.append(f"{model}: {len(failures(model))} runs failed without a game, left out")
    new = [m for m in new if states[m] == "ok"]
    chosen = [m for m in new if m in by_hand]   # a person picked these: they come first, without a monthly limit
    if chosen:
        return _if_quota(out, quota, chosen[0], "started by hand, but it has no games yet")
    if not new:
        return out("wait", "no new models on Kaggle")
    if len(this_month) >= MAX_NEW_PER_MONTH:
        return out("wait", f"{len(this_month)} models were added this month, the limit is {MAX_NEW_PER_MONTH} "
                           f"(waiting: {', '.join(new)})")
    if len(new) > 1:
        notes.append(f"also new, for later: {', '.join(new[1:])}")
    return _if_quota(out, quota, new[0], "new on Kaggle")


def _if_quota(out, quota, model, why):
    if quota["daily"] < MIN_DAILY:
        return out("wait", f"{model} is next ({why}), but only ${quota['daily']:.2f} of today's quota is left "
                           f"(needs ${MIN_DAILY:.2f})", model)
    if quota["monthly"] < MIN_MONTHLY:
        return out("wait", f"{model} is next ({why}), but only ${quota['monthly']:.2f} of the month's quota is left "
                           f"(keeps ${MIN_MONTHLY:.2f})", model)
    return out("run", why, model)


def gather(task: str = pool.TASK):
    """Kaggle's models, the task's runs and the quota, through the kaggle package (pinned in the workflow)."""
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    quota = {}
    for b in api.benchmarks_quota().quota_balances or []:
        period = api._format_refill_period(b.refill_period).lower()
        quota[period] = max(0.0, b.total_quota_allowed - b.quota_used)
    if not {"daily", "monthly"} <= set(quota):
        raise RuntimeError(f"unexpected quota reply: {quota}")
    with api.build_kaggle_client() as client:
        offered = [m.version.slug for m in api._fetch_all_benchmark_models(client)]
        runs = []
        for r in api._fetch_task_runs(client, task):
            state = api._clean_enum_str(r.state).lower()
            runs.append({"model": api._normalize_model_slug(r.model_version_slug),
                         "state": state if state in ("completed", "errored") else "running",
                         "started": _utc(r.start_time),
                         "ended": _utc(r.end_time) if r.state in api._TERMINAL_RUN_STATES else None})
    if not offered:
        raise RuntimeError("Kaggle listed no models")
    return offered, runs, quota


def _utc(t):
    if t is None:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def summary(d: dict, quota: dict) -> str:
    lines = [f"**Decision:** {d['action']}" + (f" {d['model']}" if d["model"] else ""), "", f"{d['reason']}.", "",
             f"Quota left: ${quota['daily']:.2f} today, ${quota['monthly']:.2f} this month."]
    lines += [f"- {n}" for n in d["notes"]]
    return "\n".join(lines)


def main(argv: List[str]) -> int:
    offered, runs, quota = gather()
    with open(MODELS_FILE) as f:
        listed = json.load(f)
    results = pool.load(turns_per_half=4, more=pool.fetch())
    d = decide(offered, results, runs, quota, listed)
    text = summary(d, quota)
    print(text)
    if argv:
        with open(argv[0], "w") as f:
            json.dump({**d, "summary": text}, f)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
