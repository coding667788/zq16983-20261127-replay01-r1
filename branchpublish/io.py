"""Loading boards and images from disk."""

from __future__ import annotations

import json
from pathlib import Path

from .errors import SpecError, UsageError
from .model import Board, parse_board


def load_json(path: str | Path) -> object:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"cannot read {p}: {exc.strerror or exc}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SpecError(
            "json", f"{p} is not valid JSON: {exc.msg}", f"line {exc.lineno} column {exc.colno}"
        ) from exc


def load_board(path: str | Path) -> Board:
    return parse_board(load_json(path))
