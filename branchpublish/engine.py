"""The protocol simulator.

Model
=====

A *maintenance action* (op) is a deterministic sequence of atomic steps.  The
simulator offers exactly the two atomic primitives the task allows: an **atomic
block write** and an **atomic version-pointer replace**.  A crash may happen
between any two steps and between any two actions; inside an adopted atomic
group nothing interior is ever durable.

Publish
-------
``publish(c)``::

    begin
    write every (domain, replica) cell of c            # atomic, per cell
    flush the manifest-digest entries of c              # read-back
    verify: >= min_served live domains serve c.version?
    commit: replace the pointer with c.version          # atomic

A candidate whose claim has been revoked is refused outright.  If verification
fails the update is *held*: the pointer does not move, because moving it to a
revision that is not durably served would be a torn read.  A marked candidate
that is held therefore fails the liveness requirement instead of silently being
"safe" by never publishing.

Withdraw
--------
``withdraw(c)``::

    append an audit receipt                             # atomic; never erased
    revoke the claim of c.version                       # atomic
    if the pointer names a version under that claim:
        replace the pointer with the nearest authorised ancestor still served

The window between the revoke and the pointer replace is the interesting one: a
reader, or a crash, sees a committed revision whose authorisation has been
withdrawn.  An atomic group is the only thing that hides that window, which is
what the commit-boundary optimiser is for.

Domain failure, repair and gc
-----------------------------
``fail-domain`` / ``repair-domain`` toggle one failure domain's liveness.
``gc`` releases copies no protected set needs and records them in a durable
release log, so a later observation can tell that a rollback target lost a block
because of an explicit release rather than because a newer version overwrote the
cell.

Recovery
--------
Recovery is a pure function of the durable image and the issued receipts and may
read nothing else.  It

1. fails if the committed revision is no longer served by ``min_served`` live
   domains -- a reader would see a torn or vanished revision;
2. re-enables the nearest authorised ancestor still fully served when the
   committed revision's claim was revoked;
3. fails if no such ancestor exists -- history cannot be legally re-enabled;
4. otherwise leaves the pointer alone.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable, Sequence

from .layout import (
    Geometry,
    all_geometry,
    gc_keep,
    missing_blocks,
    required_servers,
    serving_domains,
)
from .model import Board, Candidate, Op
from .state import Image

# atomic step phases
PH_BEGIN = "begin"
PH_WRITE = "write"
PH_FLUSH = "flush"
PH_VERIFY = "verify"
PH_POINTER = "pointer"
PH_RELEASE = "release"
PH_HELD = "held"
PH_REFUSED = "refused"
PH_RECEIPT = "receipt"
PH_REVOKE = "revoke"
PH_LAUNCH = "launch"
PH_GC = "gc"
PH_NOOP = "noop"

MARKER = {
    PH_BEGIN: "publish.begin",
    PH_WRITE: "stage",
    PH_FLUSH: "flush",
    PH_VERIFY: "readback",
    PH_POINTER: "commit",
    PH_RELEASE: "release",
    PH_HELD: "held",
    PH_REFUSED: "refused",
    PH_RECEIPT: "receipt",
    PH_REVOKE: "withdraw",
    PH_LAUNCH: "domain",
    PH_GC: "gc",
    PH_NOOP: "noop",
}


@dataclass(frozen=True, slots=True)
class State:
    image: Image
    down: frozenset[str]
    done: tuple[str, ...] = ()

    def key(self) -> tuple:
        return (self.image.canonical(), self.down, self.done)


@dataclass(frozen=True, slots=True)
class Step:
    """One atomic boundary inside a unit of work.

    ``image`` is the durable image after the step.  ``recover_image`` is the
    image a crash immediately after this step recovers from: inside an adopted
    atomic group that is the image at the start of the group, because the whole
    group either happened or it did not.

    ``done`` is the set of *completed* actions consistent with ``recover_image``
    -- an action interrupted by a crash has not completed.  ``completes`` marks
    the step that completes an action.
    """

    phase: str
    detail: str
    image: Image
    recover_image: Image
    down: frozenset[str]
    done: tuple[str, ...]
    op: str | None = None
    completes: bool = False

    @property
    def marker(self) -> str:
        return MARKER.get(self.phase, self.phase)


@dataclass(frozen=True, slots=True)
class Unit:
    ops: tuple[str, ...]
    group: str | None
    steps: tuple[Step, ...]

    @property
    def final(self) -> Step:
        return self.steps[-1]


@dataclass(frozen=True, slots=True)
class Recovery:
    ok: bool
    image: Image
    reason: str
    constraint: str | None = None
    detail: str = ""
    rolled_back: str | None = None


class Engine:
    """Deterministic execution plus a cache of equivalent derived states."""

    def __init__(self, board: Board):
        self.board = board
        self.geo: dict[str, Geometry] = all_geometry(board)
        self._serving: dict[tuple, tuple[str, ...]] = {}
        self._recover: dict[tuple, Recovery] = {}
        self.stats = {"serving_hits": 0, "serving_misses": 0,
                      "recover_hits": 0, "recover_misses": 0}

    # -- caching of equivalent states -------------------------------------
    def serving(self, image: Image, version: str, down: frozenset[str]) -> tuple[str, ...]:
        key = (image.canonical(), version, down)
        hit = self._serving.get(key)
        if hit is not None:
            self.stats["serving_hits"] += 1
            return hit
        self.stats["serving_misses"] += 1
        val = serving_domains(self.board, self.geo, image, version, down=down)
        self._serving[key] = val
        return val

    def served(self, image: Image, version: str, down: frozenset[str]) -> bool:
        return len(self.serving(image, version, down)) >= required_servers(self.board, down)

    def admissible(self, image: Image, version: str) -> bool:
        """Whether ``version`` may be committed at all: fully served unfaulted."""
        return self.served(image, version, frozenset())

    # -- initial state -----------------------------------------------------
    def _digests(self) -> dict[str, str]:
        if not hasattr(self, "_digest_map"):
            self._digest_map = {b.id: b.digest for b in self.board.blocks.values()}
        return self._digest_map

    def initial_state(self) -> State:
        b = self.board
        data: dict[tuple[str, str], str] = {}
        for dom, rep, blk in b.initial_cells:
            data[(dom, rep)] = blk
        durable = {(d, r, blk) for d, r, blk in b.initial_cells}
        digs = self._digests()
        manifests = tuple(
            sorted((d, r, blk, digs[blk]) for d, r, blk in b.initial_cells)
        )
        return State(
            Image(
                data=tuple(sorted(data.items())),
                durable=tuple(sorted(durable)),
                manifests=manifests,
                pointer=b.initial_version,
                withdrawn=(),
                revoked=(),
                released=(),
                commits=(b.initial_version,),
                receipts=(),
            ),
            frozenset(),
            (),
        )

    # -- one action's raw steps -------------------------------------------
    def _publish(self, state: State, cand: Candidate) -> list[Step]:
        image, down = state.image, state.down
        b = self.board
        claim = b.versions[cand.version].claim
        if claim in image.revoked:
            return [
                Step(
                    PH_REFUSED,
                    f"publish {cand.id}: refused, claim {claim!r} is revoked",
                    image, image, down, (),
                )
            ]
        steps: list[Step] = []
        cur = image
        steps.append(Step(PH_BEGIN, f"publish {cand.id}: begin", cur, cur, down, ()))
        for w in cand.writes:
            if w.domain in down:
                # a failed failure domain accepts no writes: the copy is lost
                steps.append(
                    Step(
                        PH_WRITE,
                        f"publish {cand.id}: stage {w.render()} LOST, {w.domain} has failed",
                        cur, cur, down, (),
                    )
                )
                continue
            cur = cur.with_data([(w.cell, w.block)])
            steps.append(
                Step(PH_WRITE, f"publish {cand.id}: stage {w.render()}", cur, cur, down, ())
            )
        for dom in cand.manifest_domains:
            if dom in down:
                continue
            entries = [(w.domain, w.replica, w.block) for w in cand.writes if w.domain == dom]
            if not entries:
                continue
            cur = cur.with_durable(entries, self._digests())
            steps.append(
                Step(PH_FLUSH, f"publish {cand.id}: flush manifest in {dom}", cur, cur, down, ())
            )
        served = len(self.serving(cur, cand.version, down))
        need = required_servers(b, down)
        steps.append(
            Step(
                PH_VERIFY,
                f"publish {cand.id}: readback {served}/{need} live domains serve {cand.version}",
                cur, cur, down, (),
            )
        )
        # a version may only be committed when it is fully served with no fault
        # injected: a commit that relies on a fault being ignored is no commit
        if self.admissible(cur, cand.version):
            nxt = cur.with_pointer(cand.version)
            steps.append(
                Step(
                    PH_POINTER,
                    f"publish {cand.id}: commit pointer -> {cand.version}",
                    nxt, nxt, down, (),
                )
            )
            # after the pointer moves, the writer applies the retention rule:
            # copies of superseded versions that no legal rollback target needs
            # are released.  A crash mid-release must stay safe, which is
            # exactly what the checker observes.
            cur = nxt
            drop = self._sweep_targets(cur)
            if drop:
                released = [(d, r, cur.block_at((d, r)) or "?") for d, r in drop]
                cur = cur.without_data(drop)
                cur = cur.without_durable(
                    [(d, r, blk) for (d, r, blk) in cur.durable if (d, r) in set(drop)]
                ).with_released(released)
                steps.append(
                    Step(
                        PH_RELEASE,
                        f"publish {cand.id}: release {len(drop)} superseded cell(s) "
                        f"{sorted(released)}",
                        cur, cur, down, (),
                    )
                )
        else:
            steps.append(
                Step(
                    PH_HELD,
                    f"publish {cand.id}: held, only {len(self.serving(cur, cand.version, frozenset()))} "
                    f"of {b.min_served} domains durably serve {cand.version}",
                    cur, cur, down, (),
                )
            )
        return steps

    # -- release helpers ---------------------------------------------------
    def _keep(self, image: Image) -> frozenset[str]:
        return gc_keep(self.board, self.geo, image)

    def _sweep_targets(self, image: Image) -> list[tuple[str, str]]:
        """Cells whose bytes no protected block needs any more."""
        keep = self._keep(image)
        return [(cell, blk) for cell, blk in image.data if blk not in keep] and [
            cell for cell, blk in image.data if blk not in keep
        ]

    def _withdraw(self, state: State, cand: Candidate) -> list[Step]:
        b = self.board
        image, down = state.image, state.down
        claim = b.versions[cand.version].claim
        cur = image.with_receipts([(cand.id, cand.version, "withdrawn")])
        steps = [Step(PH_RECEIPT, f"withdraw {cand.id}: receipt issued", cur, cur, down, ())]
        # revoking a claim is not the same event as withdrawing a candidate:
        # the claim may cover many versions, but this candidate's own record is
        # always withdrawn.  The candidate set and the claim set are updated in
        # the SAME atomic step, so no observation ever sees a half withdrawal.
        nxt = cur.with_revoked([claim]).with_withdrawals([cand.id])
        steps.append(
            Step(PH_REVOKE, f"withdraw {cand.id}: claim {claim!r} revoked", nxt, nxt, down, ())
        )
        cur = nxt
        if cur.pointer is not None and b.versions[cur.pointer].claim == claim:
            target = self.rollback_target(cur, down)
            if target is None:
                steps.append(
                    Step(
                        PH_HELD,
                        f"withdraw {cand.id}: the committed revision became unauthorised and no "
                        "legal rollback target exists",
                        cur, cur, down, (),
                    )
                )
            else:
                nxt = cur.with_pointer(target).with_receipts(
                    [(f"rollback:{cur.pointer}", target, "re-enabled")]
                )
                steps.append(
                    Step(
                        PH_POINTER,
                        f"withdraw {cand.id}: commit pointer -> {target} (re-enable)",
                        nxt, nxt, down, (),
                    )
                )
        return steps

    def _domain(self, state: State, dom: str, up: bool) -> list[Step]:
        if up:
            nd = frozenset(d for d in state.down if d != dom)
            detail = f"repair-domain {dom}"
        else:
            nd = state.down | {dom}
            detail = f"fail-domain {dom}"
        return [Step(PH_LAUNCH, detail, state.image, state.image, nd, ())]

    def _gc(self, state: State) -> list[Step]:
        keep = gc_keep(self.board, self.geo, state.image)
        drop = [(dom, rep) for (dom, rep), blk in state.image.data if blk not in keep]
        if not drop:
            return [
                Step(
                    PH_NOOP,
                    f"gc: nothing to release, kept {sorted(keep)}",
                    state.image, state.image, state.down, (),
                )
            ]
        released = [(d, r, state.image.block_at((d, r)) or "?") for d, r in drop]
        cur = state.image.without_data(drop)
        cur = cur.without_durable(
            [(d, r, b) for (d, r, b) in state.image.durable if b not in keep]
        ).with_released(released)
        return [
            Step(
                PH_GC,
                f"gc: released {len(drop)} cell(s) {sorted(released)}, kept {sorted(keep)}",
                cur, cur, state.down, (),
            )
        ]

    def _raw_steps(self, state: State, oid: str) -> list[Step]:
        op: Op = self.board.ops[oid]
        if op.kind == "publish":
            steps = self._publish(state, self.board.candidates[op.candidate])
        elif op.kind == "withdraw":
            steps = self._withdraw(state, self.board.candidates[op.candidate])
        elif op.kind == "fail-domain":
            steps = self._domain(state, op.domain, up=False)
        elif op.kind == "repair-domain":
            steps = self._domain(state, op.domain, up=True)
        else:
            steps = self._gc(state)
        return [replace(s, op=oid) for s in steps]

    # -- units -------------------------------------------------------------
    def unit_steps(self, state: State, op_ids: Sequence[str], group: str | None) -> list[Step]:
        """Steps of one scheduling unit, with atomic-group collapsing applied."""
        start_done = state.done
        start_image = state.image
        cur = state
        collected: list[Step] = []
        for oid in op_ids:
            raw = self._raw_steps(cur, oid)
            pre_done = cur.done
            # within one action, only its final step flips "completed"
            tagged = [
                replace(s, done=(pre_done + (oid,) if i == len(raw) - 1 else pre_done),
                        completes=(i == len(raw) - 1), op=oid)
                for i, s in enumerate(raw)
            ]
            collected.extend(tagged)
            cur = State(tagged[-1].image, tagged[-1].down, tagged[-1].done)
        if group is not None and collected:
            last = len(collected) - 1
            collapsed: list[Step] = []
            for i, s in enumerate(collected):
                if i == last:
                    collapsed.append(replace(s, recover_image=s.image,
                                             done=start_done + tuple(op_ids)))
                else:
                    collapsed.append(replace(s, recover_image=start_image, done=start_done,
                                             completes=False))
            collected = collapsed
        return collected

    def run(self, schedule_order: Iterable[str], adopted: frozenset[str]) -> list[Unit]:
        """Execute a schedule, collapsing adopted groups into atomic units."""
        b = self.board
        state = self.initial_state()
        order = list(schedule_order)
        units: list[Unit] = []
        i = 0
        while i < len(order):
            oid = order[i]
            gid = b.group_of.get(oid)
            if gid is not None and gid in adopted:
                members = tuple(o for o in order if o in b.groups[gid].ops)
                steps = self.unit_steps(state, members, gid)
                units.append(Unit(members, gid, tuple(steps)))
                state = State(steps[-1].image, steps[-1].down, steps[-1].done)
                i += len(members)
            else:
                steps = self.unit_steps(state, (oid,), None)
                units.append(Unit((oid,), None, tuple(steps)))
                state = State(steps[-1].image, steps[-1].down, steps[-1].done)
                i += 1
        return units

    def _rollback_targets(self, image: Image) -> list[str]:
        """Ancestors of committed history whose claim is still authorised."""
        b = self.board
        out: list[str] = []
        for v in image.commits:
            for anc in b.version_chain(v)[1:]:
                if b.versions[anc].claim in image.revoked:
                    continue
                if anc not in out:
                    out.append(anc)
        return out

    # -- rollback ----------------------------------------------------------
    def rollback_target(self, image: Image, down: frozenset[str]) -> str | None:
        """Nearest authorised ancestor of committed history still fully served.

        Candidates are considered nearest first: the committed version first,
        then the versions the commit log named, then their ancestors.
        """
        b = self.board
        if image.pointer is None:
            return None
        for start in (image.pointer, *reversed(image.commits)):
            for anc in b.version_chain(start)[1:]:
                if b.versions[anc].claim in image.revoked:
                    continue
                if self.served(image, anc, down):
                    return anc
        return None

    # -- recovery ----------------------------------------------------------
    def recover(self, image: Image, down: frozenset[str]) -> Recovery:
        key = (image.canonical(), down)
        hit = self._recover.get(key)
        if hit is not None:
            self.stats["recover_hits"] += 1
            return hit
        self.stats["recover_misses"] += 1
        val = self._recover_uncached(image, down)
        self._recover[key] = val
        return val

    def _recover_uncached(self, image: Image, down: frozenset[str]) -> Recovery:
        b = self.board
        ptr = image.pointer
        if ptr is None:
            return Recovery(
                False, image, "no committed revision survives",
                constraint="isolation",
                detail="the durable image names no committed revision; clearing everything is "
                       "not a permitted way to satisfy the constraints",
            )
        claim = b.versions[ptr].claim
        if claim in image.revoked:
            target = self.rollback_target(image, down)
            if target is None:
                return Recovery(
                    False, image,
                    "committed revision lost its claim and no legal rollback target is served",
                    constraint="rollback",
                    detail=(
                        f"pointer={ptr} claim {claim!r} revoked; no ancestor is both authorised "
                        "and fully served, so history cannot be re-enabled"
                    ),
                )
            fixed = image.with_pointer(target).with_receipts(
                [(f"rollback:{ptr}", target, "re-enabled")]
            )
            return Recovery(
                True, fixed, "re-enabled",
                detail=f"pointer {ptr} -> {target}", rolled_back=target,
            )
        if not self.served(image, ptr, down):
            miss = missing_blocks(b, self.geo, image, ptr, down=down)
            return Recovery(
                False, image, "committed revision is not recoverable",
                constraint="isolation",
                detail=(
                    f"pointer={ptr} is not durably served: unserved blocks {list(miss)}; "
                    f"faulty domains {sorted(down)}"
                ),
            )
        return Recovery(True, image, "ok")
