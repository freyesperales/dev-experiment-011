"""Command-line entry point for gauntlet.

    python -m gauntlet run --server "python examples/server_good.py"
    python -m gauntlet run --server "python examples/server_buggy.py" --fail-on high

Exit codes make it a drop-in CI gate:
    0  clean, or no finding at/above --fail-on
    1  a finding at/above --fail-on was found  (default threshold: HIGH)
    2  the audit itself could not run (handshake/discovery failed)
    3  bad usage
"""

from __future__ import annotations

import argparse
import shlex
import sys

from .engine import Severity, audit
from .report import render_json, render_text

_SEV_BY_NAME = {s.label.lower(): s for s in Severity}


def _parse_server(spec: str) -> list[str]:
    # shlex with posix=False keeps Windows paths (backslashes) intact.
    argv = shlex.split(spec, posix=False)
    # Strip surrounding quotes shlex may leave on tokens in non-posix mode.
    cleaned = [a[1:-1] if len(a) >= 2 and a[0] == a[-1] and a[0] in "\"'" else a for a in argv]
    if not cleaned:
        raise ValueError("empty --server command")
    return cleaned


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gauntlet", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run the conformance gauntlet against an MCP stdio server")
    run.add_argument("--server", required=True, help="command that launches the MCP server, e.g. \"python server.py\"")
    run.add_argument("--fail-on", default="high", choices=list(_SEV_BY_NAME), help="minimum severity that fails CI (default: high)")
    run.add_argument("--timeout", type=float, default=15.0, help="per-request timeout in seconds (default: 15)")
    run.add_argument("--seed", type=int, default=1729, help="deterministic generation seed (default: 1729)")
    run.add_argument("--json", action="store_true", help="emit the machine-readable JSON report")
    run.add_argument("--cwd", default=None, help="working directory for the server process")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd != "run":  # pragma: no cover - argparse enforces
        return 3

    try:
        command = _parse_server(args.server)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3

    report = audit(command, timeout=args.timeout, seed=args.seed, cwd=args.cwd)

    if args.json:
        print(render_json(report))
    else:
        print(render_text(report))

    if report.error:
        return 2

    threshold = _SEV_BY_NAME[args.fail_on]
    worst = report.max_severity()
    if worst is not None and worst >= threshold:
        if not args.json:
            print(f"\nFAIL: found {worst.label} finding(s) at/above threshold {threshold.label}.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
