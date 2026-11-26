"""JSON command line interface.

Commands
--------
``check``            verify one board and report the witness
``solve``            choose the minimum-cost atomic boundaries
``plan``             check + solve in one JSON document
``replay``           replay the witness history of a board and print its log
``normalise``        parse a board, print the canonical derived model
``verify-evidence``  re-run a reported witness history and confirm it still fails

Every command reads a board from a file (or ``-`` for stdin) and writes a single
JSON object to stdout.  Exit code 0 means the command ran; ``check``/``solve``
also set exit code 1 when the board does not satisfy the constraints, so it can
be used in CI.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .checker import Checker, liveness
from .engine import Engine
from .errors import SpecError, UsageError
from .io import load_board, load_json
from .layout import all_geometry, retention_targets, valid_index
from .model import parse_board
from .opt import Optimiser
from .state import revision_view


def _emit(doc: dict) -> None:
    json.dump(doc, sys.stdout, indent=2, sort_keys=False, ensure_ascii=False)
    sys.stdout.write("\n")


def _board(args) -> "Board":
    if args.board == "-":
        raw = json.loads(sys.stdin.read())
        return parse_board(raw)
    return load_board(args.board)


def _parse_adopted(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(x.strip() for x in raw.split(",") if x.strip())


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_check(args) -> int:
    board = _board(args)
    engine = Engine(board)
    checker = Checker(board, engine)
    adopted = _parse_adopted(args.adopt)
    unknown = sorted(adopted - set(board.groups))
    if unknown:
        raise UsageError(f"unknown group(s) to adopt: {unknown}; registered: {sorted(board.groups)}")
    result = checker.check(adopted=adopted, recovery_depth=args.recovery_depth)
    live = liveness(board, engine, adopted)
    live_ok = all(v["satisfied"] for v in live.values())
    doc = {
        "command": "check",
        "case_id": board.case_id,
        "adopted": sorted(adopted),
        "recovery_depth": args.recovery_depth,
        "ok": result.ok and live_ok,
        "constraints_ok": result.ok,
        "liveness_ok": live_ok,
        "observations": result.observations,
        "violation_count": len(result.violations),
        "by_constraint": result.counts(),
        "witness": result.witness.to_json() if result.witness else None,
        "liveness": live,
        "engine": engine.stats,
    }
    if args.verbose:
        doc["violations"] = [v.to_json() for v in result.violations[: args.limit]]
        doc["log"] = list(result.log)
    _emit(doc)
    return 0 if doc["ok"] else 1


def cmd_solve(args) -> int:
    board = _board(args)
    engine = Engine(board)
    opt = Optimiser(board, engine)
    doc = opt.solve()
    doc["command"] = "solve"
    doc["case_id"] = board.case_id
    doc["groups"] = [
        {"id": g.id, "ops": list(g.ops), "cost": g.cost} for g in board.groups.values()
    ]
    doc["engine"] = engine.stats
    _emit(doc)
    return 0 if doc["feasible"] else 1


def cmd_plan(args) -> int:
    board = _board(args)
    engine = Engine(board)
    checker = Checker(board, engine)
    base = checker.check(adopted=frozenset(), recovery_depth=args.recovery_depth)
    opt = Optimiser(board, engine)
    solved = opt.solve()
    doc = {
        "command": "plan",
        "case_id": board.case_id,
        "baseline": {
            "ok": base.ok,
            "observations": base.observations,
            "violation_count": len(base.violations),
            "witness": base.witness.to_json() if base.witness else None,
        },
        "solution": solved,
        "liveness": liveness(board, engine,
                             frozenset(solved["chosen"]["adopted"]) if solved["chosen"] else frozenset()),
        "engine": engine.stats,
    }
    _emit(doc)
    return 0 if solved["feasible"] else 1


def cmd_replay(args) -> int:
    """Replay a single schedule and dump every observation's state."""
    board = _board(args)
    engine = Engine(board)
    checker = Checker(board, engine)
    adopted = _parse_adopted(args.adopt)
    target = None
    for s in board.schedules:
        if s.id == args.schedule:
            target = s
    if target is None:
        raise UsageError(f"no schedule {args.schedule!r}; known: {[s.id for s in board.schedules]}")
    result = checker.check(
        adopted=adopted, schedules=[target], recovery_depth=args.recovery_depth
    )
    _emit(
        {
            "command": "replay",
            "case_id": board.case_id,
            "schedule": target.id,
            "adopted": sorted(adopted),
            "ok": result.ok,
            "observations": result.observations,
            "violation_count": len(result.violations),
            "witness": result.witness.to_json() if result.witness else None,
            "log": list(result.log),
        }
    )
    return 0 if result.ok else 1


def cmd_normalise(args) -> int:
    board = _board(args)
    engine = Engine(board)
    geo = all_geometry(board)
    _emit(
        {
            "command": "normalise",
            "case_id": board.case_id,
            "domains": list(board.domains),
            "versions": [
                {
                    "id": v.id,
                    "parent": v.parent,
                    "claim": v.claim,
                    "fields": {ns: blk for ns, blk in v.fields},
                    "resolved": {ns: blk for ns, blk in revision_view(board, v.id).fields},
                    "manifest": [e.block for e in geo[v.id].manifest],
                }
                for v in board.versions.values()
            ],
            "candidates": [
                {
                    "id": c.id,
                    "version": c.version,
                    "writes": [w.render() for w in c.writes],
                    "manifest_domains": list(c.manifest_domains),
                }
                for c in board.candidates.values()
            ],
            "groups": {g.id: {"ops": list(g.ops), "cost": g.cost} for g in board.groups.values()},
            "schedules": {s.id: list(s.order) for s in board.schedules},
            "fault_menu": list(board.fault_menu),
            "min_served": board.min_served,
            "gc_scope": board.gc_scope,
            "initial": {
                "version": board.initial_version,
                "cells": [f"{d}/{r}={b}" for d, r, b in board.initial_cells],
            },
            "marked_candidates": list(board.marked),
            "op_order": list(board.op_order),
        }
    )
    return 0


def cmd_verify_evidence(args) -> int:
    """Re-run a board and confirm the reported witness is still reproduced."""
    board = _board(args)
    engine = Engine(board)
    result = Checker(board, engine).check(
        adopted=_parse_adopted(args.adopt), recovery_depth=args.recovery_depth
    )
    if result.witness is None:
        _emit({"command": "verify-evidence", "reproduced": False, "reason": "no violation"})
        return 1
    expected = args.expect
    reproduced = expected is None or expected in {result.witness.observation,
                                                  result.witness.history[-1]}
    _emit(
        {
            "command": "verify-evidence",
            "reproduced": reproduced,
            "witness": result.witness.to_json(),
        }
    )
    return 0 if reproduced else 1


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="branchpublish",
        description="Offline verification of multi-writer policy commit protocols.",
    )
    p.add_argument("--version", action="version", version=f"branchpublish {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("board", help="path to a board JSON file, or - for stdin")
        sp.add_argument("--adopt", default="", help="comma-separated group ids to make atomic")
        sp.add_argument(
            "--recovery-depth",
            type=int,
            default=2,
            help="how many further crashes may be explored inside the next update (default 2)",
        )

    sp = sub.add_parser("check", help="verify a board")
    common(sp)
    sp.add_argument("-v", "--verbose", action="store_true")
    sp.add_argument("--limit", type=int, default=24)
    sp.set_defaults(func=cmd_check)

    sp = sub.add_parser("solve", help="choose the minimum-cost atomic boundaries")
    common(sp)
    sp.set_defaults(func=cmd_solve)

    sp = sub.add_parser("plan", help="baseline check plus the minimum-cost plan")
    common(sp)
    sp.set_defaults(func=cmd_plan)

    sp = sub.add_parser("replay", help="dump every observation of one schedule")
    common(sp)
    sp.add_argument("--schedule", required=True)
    sp.set_defaults(func=cmd_replay)

    sp = sub.add_parser("normalise", help="print the canonical derived model")
    sp.add_argument("board")
    sp.set_defaults(func=cmd_normalise)

    sp = sub.add_parser("verify-evidence", help="confirm a reported witness is reproduced")
    common(sp)
    sp.add_argument("--expect", default=None, help="expected observation id or history tail")
    sp.set_defaults(func=cmd_verify_evidence)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SpecError as exc:
        _emit({"error": exc.code, "message": str(exc), "path": exc.path})
        return 2
    except UsageError as exc:
        _emit({"error": "usage", "message": str(exc)})
        return 2
    except BrokenPipeError:  # pragma: no cover - pipe closed early
        return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
