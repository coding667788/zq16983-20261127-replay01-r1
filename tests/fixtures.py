"""Shared test fixtures: paths, board loading and small synthetic boards."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CASES = ROOT / "cases"


def case_path(name: str) -> Path:
    return CASES / name


def load(name: str):
    from branchpublish.io import load_board

    return load_board(str(case_path(name)))


def board_from_obj(obj: dict):
    from branchpublish.model import parse_board

    return parse_board(obj)


def base_board(**overrides) -> dict:
    """A minimal, valid board object that individual tests may mutate."""
    doc = {
        "case_id": "test",
        "description": "test board",
        "domains": ["d1", "d2", "d3"],
        "blocks": [
            {"id": "b-a", "digest": "sha256:" + "a" * 64, "domains": ["d1", "d2", "d3"]},
            {"id": "b-b", "digest": "sha256:" + "b" * 64, "domains": ["d1", "d2", "d3"]},
        ],
        "versions": [
            {"id": "v0", "parent": None, "claim": "c1", "fields": {"core": "b-a"}},
            {"id": "v1", "parent": "v0", "claim": "c1", "fields": {"rules": "b-b"}},
        ],
        "candidates": [
            {
                "id": "cand1",
                "version": "v1",
                "writes": [
                    {"domain": "d1", "replica": "a", "block": "b-b"},
                    {"domain": "d2", "replica": "a", "block": "b-b"},
                ],
            }
        ],
        "ops": [
            {"id": "op1", "kind": "publish", "candidate": "cand1"},
            {"id": "op2", "kind": "gc"},
        ],
        "groups": [],
        "schedules": [{"id": "s1", "order": ["op1", "op2"]}],
        "fault_menu": ["d3"],
        "min_served": 2,
        "gc_scope": "reachable",
        "initial": {"version": "v0"},
        "marked_candidates": ["cand1"],
    }
    doc.update(overrides)
    return doc


def deep_clone(obj):
    return json.loads(json.dumps(obj))


def run_cli(argv, stdin: str | None = None, cwd=None):
    """Run the CLI in-process and return (exit_code, parsed_json_or_none, text)."""
    import contextlib
    import io
    from branchpublish.cli import main

    buf = io.StringIO()
    old_stdin = sys.stdin
    try:
        if stdin is not None:
            sys.stdin = io.StringIO(stdin)
        with contextlib.redirect_stdout(buf):
            code = main(argv)
    finally:
        sys.stdin = old_stdin
    text = buf.getvalue()
    try:
        doc = json.loads(text) if text.strip() else None
    except json.JSONDecodeError:
        doc = None
    return code, doc, text
