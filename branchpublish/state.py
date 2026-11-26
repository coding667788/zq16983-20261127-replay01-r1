"""Durable image, observations and the resolved revision view.

The *durable image* is everything the simulator may keep across a power cut:
block bytes per cell, the manifest-durable bit per cell, the committed version
pointer, the withdrawal set, the revoked-claim set, the gc release log and the
issued receipts.  Nothing else survives.  Every derived fact the checker needs
is reconstructed from the image, never carried in memory.

An *observation* is what may be observed at an instant after any recovery.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable

from .model import Board

# observation kinds
READ = "READ"
RECOVER = "RECOVER"
REBOOT = "REBOOT"
RESTART = "RESTART"
FINAL = "FINAL"

# instantaneous observations (between maintenance actions)
POINT_KINDS = (READ, RECOVER, REBOOT)
# observations emitted once per completed maintenance action
STEP_KINDS = (RESTART, FINAL)

#: constraint names, in the order violations are ranked
CONSTRAINTS = ("isolation", "withdrawal", "recovery", "rollback")
RANK = {name: i for i, name in enumerate(CONSTRAINTS)}

Cell = tuple[str, str]             # (domain, replica)
CellBlock = tuple[str, str, str]   # (domain, replica, block)
Receipt = tuple[str, str, str]     # (candidate, version, reason)


@dataclass(frozen=True, slots=True)
class Image:
    """Everything that survives a crash.

    ``data``      cell -> block id whose bytes are durable there
    ``durable``   (domain, replica, block) entries whose digest is confirmed
    ``pointer``   committed version id, or ``None`` before the first commit
    ``withdrawn`` candidates whose publication has been retracted
    ``revoked``   claims that have been revoked
    ``released``  (domain, replica, block) cells an explicit gc released
    ``commits``   every version the pointer has ever named, in order: the
                  durable commit log a rollback target is drawn from
    ``receipts``  append-only audit receipts; a receipt is never erased
    """

    data: tuple[tuple[Cell, str], ...]
    durable: tuple[CellBlock, ...]
    manifests: tuple[tuple[Cell, str, str], ...]   # (domain, replica, block, digest)
    pointer: str | None
    withdrawn: tuple[str, ...]
    revoked: tuple[str, ...]
    released: tuple[CellBlock, ...]
    commits: tuple[str, ...]
    receipts: tuple[Receipt, ...]

    # -- rebuilding --------------------------------------------------------
    def data_map(self) -> dict[Cell, str]:
        return dict(self.data)

    def durable_set(self) -> set[CellBlock]:
        return set(self.durable)

    def with_data(self, writes: Iterable[tuple[Cell, str]]) -> "Image":
        m = self.data_map()
        for cell, blk in writes:
            m[cell] = blk
        return replace(self, data=tuple(sorted(m.items())))

    def without_data(self, cells: Iterable[Cell]) -> "Image":
        drop = set(cells)
        return replace(self, data=tuple(kv for kv in self.data if kv[0] not in drop))

    def with_durable(
        self, entries: Iterable[CellBlock], digests: dict[str, str] | None = None
    ) -> "Image":
        """Confirm a digest entry at a cell, so that cell serves the block.

        ``digests`` maps block id -> digest for the manifest entries being
        flushed; the manifest is durable only once the digest entry is
        confirmed per cell, which is what makes a crash between a data write and
        its flush visible as an *unserved* copy rather than a silently torn one.
        """
        have = self.durable_set()
        dur = set(self.durable)
        mans = {(d, r, b): dg for d, r, b, dg in self.manifests}
        for e in entries:
            dur.add(e)
            if digests is not None and e[2] in digests:
                mans[e] = digests[e[2]]
        return replace(
            self,
            durable=tuple(sorted(dur)),
            manifests=tuple(sorted((c[0], c[1], c[2], dg) for c, dg in mans.items())),
        )

    def without_durable(self, entries: Iterable[CellBlock]) -> "Image":
        drop = set(entries)
        dur = tuple(x for x in self.durable if x not in drop)
        return replace(
            self,
            durable=dur,
            manifests=tuple(x for x in self.manifests if (x[0], x[1], x[2]) not in drop),
        )

    def with_pointer(self, version: str | None) -> "Image":
        if version is None or (self.commits and self.commits[-1] == version):
            return replace(self, pointer=version)
        return replace(self, pointer=version, commits=self.commits + (version,))

    def with_withdrawals(self, cands: Iterable[str]) -> "Image":
        have = set(self.withdrawn)
        out = list(self.withdrawn)
        for c in sorted(cands):
            if c not in have:
                out.append(c)
                have.add(c)
        return replace(self, withdrawn=tuple(sorted(out)))

    def with_revoked(self, claims: Iterable[str]) -> "Image":
        have = set(self.revoked)
        out = list(self.revoked)
        for c in sorted(claims):
            if c not in have:
                out.append(c)
                have.add(c)
        return replace(self, revoked=tuple(sorted(out)))

    def with_released(self, cells: Iterable[CellBlock]) -> "Image":
        have = set(self.released)
        out = list(self.released)
        for c in cells:
            if c not in have:
                out.append(c)
                have.add(c)
        return replace(self, released=tuple(sorted(out)))

    def with_receipts(self, extra: Iterable[Receipt]) -> "Image":
        have = set(self.receipts)
        out = list(self.receipts)
        for r in sorted(extra):
            if r not in have:
                out.append(r)
                have.add(r)
        return replace(self, receipts=tuple(sorted(out)))

    # -- views -------------------------------------------------------------
    def cells_of_block(self, block: str) -> list[Cell]:
        return [c for c, b in self.data if b == block]

    def domains_of_block(self, block: str) -> set[str]:
        return {c[0] for c in self.cells_of_block(block)}

    def block_at(self, cell: Cell) -> str | None:
        return self.data_map().get(cell)

    def canonical(self) -> tuple:
        return (
            self.data,
            self.durable,
            self.manifests,
            self.pointer,
            self.withdrawn,
            self.revoked,
            self.released,
            self.commits,
            self.receipts,
        )


EMPTY = Image(
    data=(), durable=(), manifests=(), pointer=None, withdrawn=(), revoked=(),
    released=(), commits=(), receipts=(),
)


@dataclass(frozen=True, slots=True)
class Observation:
    """One observable instant: an id, where it sits, and what can be read."""

    id: str
    kind: str
    index: int
    op: str | None
    down: tuple[str, ...]
    prefix: tuple[str, ...]
    steps: tuple[str, ...]
    image: Image

    def render(self) -> str:
        ptr = self.image.pointer or "NONE"
        fault = ",".join(self.down) if self.down else "-"
        return (
            f"{self.kind} {self.id} @{self.index} down={fault} pointer={ptr} "
            f"done={list(self.prefix)}"
        )


@dataclass(frozen=True, slots=True)
class RevisionView:
    """A committed revision as a reader resolves it.

    ``fields`` is the flattened view (nearest version along the parent chain
    wins); ``sources`` says which version supplied each namespace.
    """

    version: str
    fields: tuple[tuple[str, str], ...]
    sources: tuple[tuple[str, str], ...]

    def field_map(self) -> dict[str, str]:
        return dict(self.fields)


def revision_view(board: Board, version_id: str | None) -> RevisionView | None:
    if version_id is None:
        return None
    chain = board.version_chain(version_id)
    fields: dict[str, str] = {}
    sources: dict[str, str] = {}
    for vid in chain:            # nearest first
        for ns, blk in board.versions[vid].fields:
            if ns not in fields:
                fields[ns] = blk
                sources[ns] = vid
    return RevisionView(
        version=version_id,
        fields=tuple(sorted(fields.items())),
        sources=tuple(sorted(sources.items())),
    )
