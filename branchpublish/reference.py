"""Small-scale reference: exhaustive exploration, cross-checked against the engine.

The production checker is clever: it caches serves, collapses groups, and does
not re-expand every branch.  This module is deliberately dumb.  It enumerates
*every* interleaving of atomic steps by hand -- every crash point, every fault,
every recovery continuation -- with no sharing, and derives the same four
constraints from scratch.  The test suite then asserts that the two agree on
small boards, which is the point of having a reference at all.

The reference is exponential and is only meant for boards of a handful of
actions on two or three failure domains.  ``max_paths`` bounds it so a mistake
in a test board fails loudly instead of hanging.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import count
from typing import Sequence

from .engine import Engine, State, Step, Unit
from .layout import required_servers, valid_index
from .model import Board
from .state import Image, revision_view

CONSTRAINTS = ("isolation", "withdrawal", "recovery", "rollback")


@dataclass(frozen=True, slots=True)
class Finding:
    constraint: str
    observation: str
    detail: str
    path: tuple[str, ...]
    steps: int

    def render(self) -> str:
        return f"[{self.constraint}] {self.observation}: {self.detail} (after {self.steps} steps)"


class Reference:
    """Brute-force exploration of every admissible path."""

    def __init__(self, board: Board, engine: Engine | None = None, *, max_paths: int = 200_000):
        self.board = board
        self.engine = engine or Engine(board)
        self.geo = self.engine.geo
        self.max_paths = max_paths
        self.paths = 0
        self.findings: list[Finding] = []
        self._obs = count()

    # -- constraint checks, written independently of checker.py ------------
    def violations(self, image: Image, down: frozenset[str]) -> list[tuple[str, str]]:
        b = self.board
        out: list[tuple[str, str]] = []
        ptr = image.pointer

        # isolation: one live domain must be able to serve every resolved field
        if ptr is None:
            out.append(("isolation", "no committed revision"))
        else:
            view = revision_view(b, ptr)
            index = valid_index(image)
            ok = False
            for dom in b.domains:
                if dom in down:
                    continue
                if all(dom in index.get(blk, {}) for _ns, blk in view.fields):
                    ok = True
                    break
            if not ok:
                out.append(("isolation", f"no single live domain serves every field of {ptr}"))

        # withdrawal: a revoked claim or a withdrawn candidate must not be committed
        if ptr is not None:
            if b.versions[ptr].claim in image.revoked:
                out.append(("withdrawal", f"{ptr} is committed under a revoked claim"))
            for cid in image.withdrawn:
                if b.candidates[cid].version == ptr:
                    out.append(("withdrawal", f"withdrawn candidate {cid} is committed"))

        # recovery: enough live domains complete the committed revision
        if ptr is not None:
            need = required_servers(b, down)
            have = len(self.engine.serving(image, ptr, down))
            if have < need:
                out.append(
                    ("recovery", f"{ptr} served by {have}, needs {need} with {sorted(down)} down")
                )

            # rollback: every structurally obligated version keeps its blocks
            index = valid_index(image)
            lost: list[str] = []
            for v in image.commits:
                for vid in (v, *b.version_chain(v)[1:]):
                    if b.versions[vid].claim in image.revoked:
                        continue
                    owners = b.candidates_for(vid)
                    if owners and all(o in image.withdrawn for o in owners):
                        continue
                    for e in self.geo[vid].manifest:
                        if e.block not in index:
                            lost.append(f"{e.block}@{vid}")
            if lost:
                out.append(("rollback", f"retention broken: {sorted(set(lost))}"))
            if b.versions[ptr].claim in image.revoked and not any(
                b.versions[a].claim not in image.revoked
                and self.engine.serving(image, a, down)
                for a in b.version_chain(ptr)[1:]
            ):
                out.append(("rollback", "no authorised ancestor can be re-enabled"))
        return out

    def _record(self, image: Image, down: frozenset[str], path: tuple[str, ...], tag: str) -> None:
        self.paths += 1
        if self.paths > self.max_paths:
            raise RuntimeError(
                f"reference exploration exceeded {self.max_paths} paths; use a smaller board"
            )
        for name, detail in self.violations(image, down):
            self.findings.append(
                Finding(name, f"{tag}#{next(self._obs)}", detail, path, len(path))
            )

    # -- exploration ------------------------------------------------------
    def _units(self, order: Sequence[str], adopted: frozenset[str]) -> list[Unit]:
        return self.engine.run(order, adopted)

    def explore(self, order: Sequence[str], adopted: frozenset[str]) -> None:
        units = self._units(order, adopted)
        start = self.engine.initial_state()
        self._record(start.image, start.down, ("start",), "init")
        self._walk(units, 0, 0, start, ("start",))

    def _walk(self, units: list[Unit], ui: int, j: int, state: State, path: tuple[str, ...]) -> None:
        if ui >= len(units):
            self._record(state.image, state.down, path, "end")
            return
        unit = units[ui]
        # recompute the unit from the state reached, so the traversal is honest
        steps = self.engine.unit_steps(state, unit.ops, unit.group)
        if not steps:
            self._walk(units, ui + 1, 0, state, path)
            return
        if j >= len(steps):
            self._walk(units, ui + 1, 0, state, path)
            return
        step = steps[j]
        grouped = unit.group is not None and len(steps) > 1
        visible = (not grouped) or j == len(steps) - 1
        p = path + (step.detail,)
        if visible:
            self._record(step.image, step.down, p, f"step{ui}.{j}")

        if j + 1 < len(steps):
            self._walk(units, ui, j + 1, State(step.image, step.down, step.done), p)
        else:
            self._walk(units, ui + 1, 0, State(step.image, step.down, step.done), p)

        # a crash here, then recovery, then one more action, then stop
        rec = self.engine.recover(step.recover_image, step.down)
        if not rec.ok:
            self.paths += 1
            self.findings.append(
                Finding(
                    rec.constraint or "recovery",
                    f"crash{ui}.{j}#{next(self._obs)}",
                    rec.detail or rec.reason,
                    p,
                    len(p),
                )
            )
            return
        done = state.done if grouped and j != len(steps) - 1 else step.done
        self._record(rec.image, step.down, p + ("recovered",), f"crash{ui}.{j}")
        if ui + 1 < len(units):
            nxt = units[ui + 1]
            tail = self.engine.unit_steps(
                State(rec.image, step.down, done), nxt.ops, nxt.group
            )
            for k, s2 in enumerate(tail):
                vis = nxt.group is None or k == len(tail) - 1
                p2 = p + (f"after-recovery:{s2.detail}",)
                if vis:
                    self._record(s2.image, s2.down, p2, f"reboot{ui}.{j}.{k}")
                    rec2 = self.engine.recover(s2.recover_image, s2.down)
                    if not rec2.ok:
                        self.paths += 1
                        self.findings.append(
                            Finding(
                                rec2.constraint or "recovery",
                                f"crash2:{ui}.{j}.{k}#{next(self._obs)}",
                                rec2.detail or rec2.reason,
                                p2,
                                len(p2),
                            )
                        )


def minor_findings(reference: Reference) -> list[Finding]:
    """Findings with the shortest paths, deduplicated by content."""
    seen: set[tuple[str, str]] = set()
    out: list[Finding] = []
    for f in sorted(reference.findings, key=lambda x: (x.steps, CONSTRAINTS.index(x.constraint))):
        key = (f.constraint, f.detail)
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
    return out
