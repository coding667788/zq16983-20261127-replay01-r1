"""Digest helpers.

Block digests are registry facts.  The board never supplies block *bytes*, so
the verifier cannot be fooled into reading forged content: a manifest entry is
trustworthy exactly when the block id registered for that namespace and the
digest registered for that block agree at a cell whose digest entry is durable.
"""

from __future__ import annotations

import hashlib

PREFIX = "sha256:"
HEX = frozenset("0123456789abcdef")


def digest_ok(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith(PREFIX):
        return False
    body = value[len(PREFIX):]
    return len(body) == 64 and set(body) <= HEX


def make_digest(text: str) -> str:
    return PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()


def body(digest: str) -> str:
    return digest[len(PREFIX):] if digest.startswith(PREFIX) else digest


def digest_matches(block_digest: str, entry_digest: str) -> bool:
    """A manifest entry confirms a block only when the digests agree exactly."""
    return digest_ok(block_digest) and digest_ok(entry_digest) and block_digest == entry_digest
