"""Errors raised while reading a board or driving the CLI."""

from __future__ import annotations


class SpecError(ValueError):
    """The board is not a usable specification."""

    def __init__(self, code: str, message: str, path: str | None = None):
        self.code = code
        self.path = path
        super().__init__(f"{code}: {message}" + (f" (at {path})" if path else ""))


class UsageError(ValueError):
    """The command line was used incorrectly."""
