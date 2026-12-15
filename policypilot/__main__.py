"""PolicyPilot command line.

    python -m policypilot build                  # ingest the corpus, apply the change releases, build every index
    python -m policypilot build --through none   # base corpus only (no change releases)
    python -m policypilot ask "question" --as-of 2026-11-23 [--stage base]
    python -m policypilot run [--questions FILE] [--out FILE] [--stage NAME]
"""
from __future__ import annotations

import argparse
import sys
import time


def build(argv) -> None:
    ap = argparse.ArgumentParser(prog="python -m policypilot build")
    ap.add_argument("--through", help="apply change releases only up to this one (name prefix, e.g. release-01); 'none' = base corpus only")
    ap.add_argument("--no-cache", action="store_true", help="re-parse every file (default: reuse unchanged parses)")
    a = ap.parse_args(argv)
    from .changes import apply
    from .ingest import pipeline
    t0 = time.time()
    print("1/2 ingest: parse every document, extract metadata, build version lineage", flush=True)
    pipeline.main(["--no-cache"] if a.no_cache else [])
    print("2/2 change releases + indexes (base snapshot, one per release, live store)", flush=True)
    apply.main(["--through", a.through] if a.through else [])
    print(f"build done in {time.time() - t0:.0f} s", flush=True)


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return
    cmd, rest = sys.argv[1], sys.argv[2:]
    if cmd == "build":
        build(rest)
    elif cmd in ("ask", "run"):
        from .agent.cli import main as agent_main
        agent_main([cmd] + rest)
    else:
        sys.exit(f"unknown command {cmd!r}\n{__doc__}")


main()
