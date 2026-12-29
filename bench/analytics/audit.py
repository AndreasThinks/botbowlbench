"""Audit independently of the analytics extractors. No text from records is exported."""

import json
from collections import Counter
from bench import version
from . import source


def check(m, root):
    row = dict(
        id=m["id"],
        pool=m["pool"],
        eligible=source.eligible(m),
        protocol=version.match_protocol(m),
        stats="ok" if all(m.get(s + "_stats") for s in ("home", "away")) else "missing",
        timeline="missing",
        frames="missing",
        transcript="missing",
        outcome=0,
        tools=0,
        linked=0,
    )
    try:
        frames, log, timeline, row["hashes"] = source.evidence(root, m)
    except Exception:
        row.update(frames="invalid", transcript="invalid", timeline="invalid")
        return row
    if log:
        row["transcript"] = "invalid"
        try:
            last = None
            for r in source.records(log):
                last = r["type"]
                row["outcome"] += last == "action_outcome"
                row["tools"] += last == "tool"
                row["linked"] += last == "tool" and bool(r.get("call_id"))
            row["transcript"] = "ok" if last == "result" else "partial"
        except Exception:
            pass
    if frames:
        row["frames"] = "invalid"
        try:
            n = 0
            for n, f in enumerate(source.decode(frames), 1):
                state = f["state"]
            row["count"] = n
            if (
                n
                and n == m.get("frames", n)
                and all(
                    state[s + "_team"]["state"]["score"] == m[s + "_score"] for s in ("home", "away")
                )
            ):
                row["frames"] = "ok"
            else:
                row["frames"] = "partial"
        except Exception:
            pass
    if timeline:
        row["timeline"] = "invalid"
        try:
            points = json.loads(timeline)
            row["timeline"] = (
                "ok" if isinstance(points, list) and len(points) == row.get("count") else "partial"
            )
        except ValueError:
            pass
    return row


def audit(root, out):
    out.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    with (out / "coverage.jsonl").open("w") as f:
        for pool, games in source.rows(root).items():
            for m in games:
                row = check(m, root)
                print(json.dumps(row, sort_keys=True), file=f)
                for kind in ("stats", "frames", "timeline", "transcript"):
                    counts["/".join([pool, row["protocol"], kind, row[kind]])] += 1
    (out / "summary.json").write_text(json.dumps(counts, indent=2, sort_keys=True))
    print(json.dumps(counts, sort_keys=True))
