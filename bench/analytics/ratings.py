"""Uncertainty-aware, refitted views over completed benchmark matches."""

from collections import defaultdict
import math
from math import erf, sqrt
import random

from bench.ratings import _Results, _rating
from bench.analytics.compare import compare as compare_models


def probability_stronger(x, cov, i, j):
    d = float(x[i] - x[j])
    v = float(cov[i][i] + cov[j][j] - 2 * cov[i][j])
    if v < -1e-10:
        raise ValueError("invalid variance of strength difference")
    if v <= 0:
        return 0.5 if d == 0 else float(d > 0)
    return 0.5 * (1 + erf(d / sqrt(2 * v)))


def _fit(matches):
    r = _Results(matches)
    for m in matches:
        r.add(m)
    if not r.ids:
        return r, None, None
    x, cov = r.fit()
    return r, x, cov


def _components(r):
    remaining = set(range(len(r.ids)))
    comps = []
    while remaining:
        start = min(remaining)
        seen = {start}
        todo = [start]
        while todo:
            i = todo.pop()
            for j in list(remaining):
                if r.N[i, j] and j not in seen:
                    seen.add(j)
                    todo.append(j)
        remaining -= seen
        comps.append(seen)
    return comps


def _connected(r):
    return len(_components(r)) <= 1


def _resample_blocks(matches, rng):
    groups = defaultdict(list)
    for m in matches:
        pair = tuple(sorted((m["home_model"], m["away_model"])))
        groups[(m.get("tournament_id"), pair)].append(m)
    blocks = list(groups.values())
    return [m for _ in blocks for m in rng.choice(blocks)] if blocks else []


def analyse(matches, *, draws=50000, bootstraps=2000):
    from .source import eligible

    matches = list(matches)
    if len({m.get("pool", "main") for m in matches}) > 1 or any(
        "status" in m and not eligible(m) for m in matches
    ):
        raise ValueError("expected one preselected completed current-protocol pool")
    r, x, cov = _fit(matches)
    connected = _connected(r)
    names = {}
    for m in matches:
        names.setdefault(m["home_model"], m.get("home_name", m["home_model"]))
        names.setdefault(m["away_model"], m.get("away_name", m["away_model"]))
    n = len(r.ids)
    agg = {k: dict(played=0, wins=0, draws=0, losses=0) for k in r.ids}
    for m in matches:
        for side, model in [("home", m["home_model"]), ("away", m["away_model"])]:
            a = agg[model]
            a["played"] += 1
            if m["winner"] == "draw":
                a["draws"] += 1
            elif m["winner"] == side:
                a["wins"] += 1
            else:
                a["losses"] += 1
    samples = [[0] * n for _ in range(5)]
    rank_hist = [[0] * (n + 1) for _ in range(n)]
    if n and draws:
        import numpy as np

        if not np.isfinite(x).all() or not np.isfinite(cov).all():
            raise ValueError("non-finite fit")
        if np.linalg.eigvalsh(cov).min() < -1e-8:
            raise ValueError("materially invalid covariance")
        gen = np.random.default_rng(729)
        # Bound temporary memory; all per-draw ranking work stays in vectorized NumPy.
        for start in range(0, draws, 1024):
            vals = gen.multivariate_normal(x, cov, size=min(1024, draws - start), check_valid="raise")
            order = np.argsort(-vals, axis=1, kind="stable")
            for k in range(5):
                for i in range(n):
                    samples[k][i] += int((order[:, : min(k + 1, n)] == i).any(axis=1).sum())
            positions = np.argsort(order, axis=1, kind="stable") + 1
            for i in range(n):
                hist = np.bincount(positions[:, i], minlength=n + 1)
                for rank, count in enumerate(hist):
                    rank_hist[i][rank] += int(count)
    models = []
    if n:
        for i, mid in enumerate(r.ids):
            a = agg[mid]
            rr = _rating(x[i], cov[i, i])
            hist = rank_hist[i]
            cum = []
            total = 0
            for count in hist:
                total += count
                cum.append(total)
            rank_lo = (
                next((k for k, v in enumerate(cum) if v >= 0.025 * (draws - 1) + 1), None)
                if draws
                else None
            )
            rank_hi = (
                next((k for k, v in enumerate(cum) if v >= 0.975 * (draws - 1) + 1), None)
                if draws
                else None
            )
            costvals = []
            measured_wins = 0
            overhead = []
            for m in matches:
                side = "home" if m["home_model"] == mid else ("away" if m["away_model"] == mid else None)
                if side:
                    v = (m.get(f"{side}_stats") or {}).get("cost")
                    uncertain = (m.get(f"{side}_stats") or {}).get("uncertain_spend_calls")
                    restart = (m.get(f"{side}_stats") or {}).get("restart_cost")
                    if type(restart) in (float, int) and math.isfinite(restart) and restart >= 0:
                        overhead.append(restart)
                    provider = (((m.get("meta") or {}).get("models") or {}).get(side) or {}).get(
                        "provider"
                    )
                    if (
                        v == 0
                        and provider not in ("botbowl", "random", "scripted")
                        and not (m.get("pool") == "kaggle" and mid == "scripted-bot")
                    ):
                        continue
                    if (
                        type(v) in (int, float)
                        and math.isfinite(v)
                        and v >= 0
                        and type(uncertain) is int
                        and uncertain == 0
                    ):
                        costvals.append(float(v))
                        measured_wins += m["winner"] == side
            models.append(
                dict(
                    id=mid,
                    name=names.get(mid, mid),
                    **rr,
                    played=a["played"],
                    wins=a["wins"],
                    draws=a["draws"],
                    losses=a["losses"],
                    rank_lo=(rank_lo if connected else None),
                    rank_hi=(rank_hi if connected else None),
                    top1=(samples[0][i] / draws if draws and connected else None),
                    top3=(samples[2][i] / draws if draws and connected else None),
                    top5=(samples[4][i] / draws if draws and connected else None),
                    cost=(sum(costvals) / len(costvals) if len(costvals) >= 8 else None),
                    cost_games=len(costvals),
                    frontier=False,
                )
            )
            models[-1].update(
                cost_omitted=a["played"] - len(costvals),
                cost_wins=measured_wins,
                cost_per_win=sum(costvals) / measured_wins if measured_wins else None,
                mean_cost_per_game=sum(costvals) / len(costvals) if costvals else None,
                restart_cost=sum(overhead) if overhead else None,
                restart_observed=len(overhead),
            )
    # Pairwise dominance on observed mean cost and unrounded fitted strength.
    for a in models:
        if connected and a["cost"] is not None:
            a["frontier"] = not any(
                b["id"] != a["id"]
                and b["cost"] is not None
                and b["cost"] <= a["cost"]
                and x[r.ix[b["id"]]] >= x[r.ix[a["id"]]]
                and (b["cost"] < a["cost"] or x[r.ix[b["id"]]] > x[r.ix[a["id"]]])
                for b in models
            )
    comparisons = []
    component = {mid: ci for ci, c in enumerate(_components(r)) for mid in (r.ids[k] for k in c)}
    for model in models:
        model.update(
            component=component[model["id"]],
            connected=connected,
            opponents=int((r.N[r.ix[model["id"]]] > 0).sum()),
        )
    for i, a in enumerate(r.ids):
        for j in range(i + 1, n):
            b = r.ids[j]
            p = probability_stronger(x, cov, i, j) if component[a] == component[b] else None
            comparisons.append(compare_models(matches, a, b, probability=p))
            reverse = compare_models(matches, b, a, probability=(1 - p if p is not None else None))
            comparisons.append(reverse)

    # Stratified tournament/pair block bootstrap refits, with disconnected/failed draws omitted.
    boot_rng = random.Random(729)
    top_counts = defaultdict(int)
    included = defaultdict(int)
    omitted_counts = dict.fromkeys(r.ids, 0)
    effective = 0
    disconnected = 0
    for _ in range(bootstraps):
        sample = _resample_blocks(matches, boot_rng)
        present = {m[k] for m in sample for k in ("home_model", "away_model")}
        for mid in r.ids:
            if mid not in present:
                omitted_counts[mid] += 1
        if not sample:
            continue
        br, bx, bc = _fit(sample)
        if not _connected(br):
            disconnected += 1
            continue
        effective += 1
        if bx is not None:
            best = max(bx)
            winners = [
                mid
                for mid, score in zip(br.ids, bx)
                if math.isclose(score, best, abs_tol=1e-12, rel_tol=0)
            ]
            for mid in winners:
                top_counts[mid] += 1 / len(winners)
            for mid in br.ids:
                included[mid] += 1
    models.sort(key=lambda row: (-row["elo"], row["id"]))
    shares = (
        {k: top_counts[k] / included[k] for k in sorted(included) if included[k]} if connected else {}
    )
    return dict(
        models=models,
        comparisons=comparisons,
        bootstrap=dict(
            requested=bootstraps,
            effective_replicates=effective,
            disconnected=disconnected,
            omitted_models=sorted(k for k, v in omitted_counts.items() if v),
            omitted_counts=omitted_counts,
            included={k: included[k] for k in r.ids},
            effective_omissions={k: effective - included[k] for k in r.ids},
            top1=shares,
            top1_stability=max(shares.values(), default=None),
            seed=729,
        ),
        population={"games": len(matches), "connected": connected, "models": n},
    )
