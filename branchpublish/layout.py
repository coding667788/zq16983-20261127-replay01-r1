"""Layout helpers used by the engine, the checker and the optimiser.

Everything here is derived from the board and a durable image; nothing is
carried in memory across a crash.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import Board
from .state import Image, revision_view


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    block: str
    digest: str


@dataclass(frozen=True, slots=True)
class Geometry:
    version: str
    manifest: tuple[ManifestEntry, ...]
    fields: tuple[tuple[str, str], ...]     # (namespace, block)
    depth: int

    def blocks(self) -> tuple[str, ...]:
        return tuple(e.block for e in self.manifest)


def geometry_of(board: Board, version: str) -> Geometry:
    view = revision_view(board, version)
    assert view is not None
    seen: dict[str, str] = {}
    for _ns, blk in view.fields:
        seen[blk] = board.blocks[blk].digest
    manifest = tuple(ManifestEntry(b, d) for b, d in sorted(seen.items()))
    return Geometry(version, manifest, view.fields, len(board.version_chain(version)))


def all_geometry(board: Board) -> dict[str, Geometry]:
    return {v: geometry_of(board, v) for v in board.versions}


# --------------------------------------------------------------------------
# what a durable image can serve
# --------------------------------------------------------------------------

def valid_index(image: Image) -> dict[str, dict[str, set[str]]]:
    """block -> domain -> replicas whose manifest entry confirms the digest.

    The durable digest entry is the *manifest*, so a copy counts only when the
    block's bytes and its digest entry are both durable at that cell.  This is
    why a crash between a data write and its flush leaves an unserved copy.
    """
    out: dict[str, dict[str, set[str]]] = {}
    data = dict(image.data)
    for dom, rep, blk, _dg in image.manifests:
        if data.get((dom, rep)) == blk:
            out.setdefault(blk, {}).setdefault(dom, set()).add(rep)
    return out


def required_servers(board: Board, down: frozenset[str]) -> int:
    """How many live domains must complete the committed revision.

    With no fault injected the publication rule applies in full: at least
    ``min_served`` distinct failure domains.  Each failed domain is allowed to
    consume one replica, because tolerating exactly that loss is what the
    replication is for; the floor is one, since a revision nobody can serve at
    all is gone.  The result is capped by the number of domains still alive.
    """
    live = len(board.domains) - len(down)
    if live <= 0:
        return 0
    return max(1, min(board.min_served - len(down), live))


def required_publication(board: Board) -> int:
    """Replicas needed to commit at all: the publication rule, never relaxed."""
    return board.min_served


def serving_domains(
    board: Board,
    geo: dict[str, Geometry],
    image: Image,
    version: str,
    *,
    down: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    """Live domains holding a complete, digest-checked copy of ``version``."""
    g = geo[version]
    index = valid_index(image)
    out: list[str] = []
    for dom in board.domains:
        if dom in down:
            continue
        if all(dom in index.get(e.block, {}) for e in g.manifest):
            out.append(dom)
    return tuple(out)


def served_blocks(
    board: Board,
    geo: dict[str, Geometry],
    image: Image,
    version: str,
    *,
    down: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    """Manifest blocks of ``version`` served by at least one live domain."""
    index = valid_index(image)
    return tuple(
        e.block
        for e in geo[version].manifest
        if any(d not in down for d in index.get(e.block, {}))
    )


def missing_blocks(
    board: Board,
    geo: dict[str, Geometry],
    image: Image,
    version: str,
    *,
    down: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    have = set(served_blocks(board, geo, image, version, down=down))
    return tuple(e.block for e in geo[version].manifest if e.block not in have)


# --------------------------------------------------------------------------
# gc protection sets
# --------------------------------------------------------------------------

def reachable_blocks(board: Board, geo: dict[str, Geometry], image: Image) -> frozenset[str]:
    """Blocks a ``gc`` with scope ``reachable`` must keep.

    The conservative policy keeps every block reachable from the committed
    revision and from every version belonging to a candidate that has not been
    withdrawn -- exactly the versions a legal rollback could re-enable.
    """
    keep: set[str] = set()
    if image.pointer is not None:
        keep.update(geo[image.pointer].blocks())
    for _cid, cand in board.candidates.items():
        keep.update(geo[cand.version].blocks())
    for t in retention_targets(board, image):
        keep.update(geo[t].blocks())
    return frozenset(keep)


def committed_blocks(board: Board, geo: dict[str, Geometry], image: Image) -> frozenset[str]:
    """Blocks a ``gc`` with scope ``committed`` keeps (the naive policy).

    It keeps exactly the committed revision's field blocks, with no regard for
    rollback: the very next generation of the payload pretends history does
    not exist.  That is the policy the checker must catch, and it is why the
    spec allows the scope to be stated but never to weaken the constraint.
    """
    if image.pointer is None:
        return frozenset()
    return frozenset(geo[image.pointer].blocks())


def gc_keep(board: Board, geo: dict[str, Geometry], image: Image) -> frozenset[str]:
    if board.gc_scope == "committed":
        # a naive scope still may not break the retention rule: the engine
        # honours the *stated* scope, and the checker reports the consequence
        return committed_blocks(board, geo, image)
    return reachable_blocks(board, geo, image)


def structural_rollback_targets(board: Board, image: Image) -> tuple[str, ...]:
    """Rollback obligations, derived from history and never from what survives.

    Every version the durable commit log has named, together with their strict
    ancestors, whose claim is not revoked and which has not been withdrawn.
    A version in the log has been published to readers and may have to be
    re-enabled, so its fields must stay retrievable.

    Deliberately independent of whether the blocks are still present: that is
    what makes destroying the copies a violation instead of a way to shrink the
    obligation.
    """
    out: set[str] = set()
    for v in image.commits:
        out.add(v)
        out.update(board.version_chain(v)[1:])
    kept: list[str] = []
    for vid in out:
        if board.versions[vid].claim in image.revoked:
            continue
        owners = board.candidates_for(vid)
        if owners and all(o in image.withdrawn for o in owners):
            continue
        kept.append(vid)
    return tuple(sorted(kept))


def retention_targets(board: Board, image: Image) -> tuple[str, ...]:
    """Everything whose manifest must survive: rollback targets and current."""
    out = set(structural_rollback_targets(board, image))
    if image.pointer is not None:
        out.add(image.pointer)
    return tuple(sorted(out))
