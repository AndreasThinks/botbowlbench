import argparse
from pathlib import Path


def allowed(root, out, action):
    if (root, out, action) == (Path("/data"), Path("/data/analytics"), "refresh"):
        return True
    return root != out and root not in out.parents and out not in root.parents


def main():
    p = argparse.ArgumentParser(description="Build read-only BotBowl analytics")
    p.add_argument("action", choices=["audit", "build", "verify", "refresh"])
    p.add_argument("--source", required=True, type=Path)
    p.add_argument("--out", "--snapshot", dest="out", required=True, type=Path)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--workers", type=int, choices=[1], default=1)
    args = p.parse_args()
    root, out = args.source.resolve(), args.out.resolve()
    if not root.is_dir() or not allowed(root, out, args.action):
        p.error("Use disjoint input and output directories")
    if root in out.parents and not (root / "bench.db").is_file():
        p.error("Missing production database")
    if args.action == "audit":
        from .audit import audit

        audit(root, out)
    else:
        from .build import run

        run(args.action, root, out, args.resume)


if __name__ == "__main__":
    main()
