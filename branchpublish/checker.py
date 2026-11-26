"""The consistency checker.

Observation model
=================

An **observation** is one instant whose state is fully specified by the durable
image, the failed-domain set and the completed-action prefix.  Five kinds exist;
what each can see is fixed here.

``READ``     a reader instant, emitted at every *visible* atomic boundary: every
             step of a standalone action, but only the terminal step of an
             adopted atomic group -- nothing inside a group is observable,
             which is exactly what "atomic" buys.
``RESTART``  a READ at the instant a withdrawal revokes a claim outside an
             atomic group.  The revoke window made explicit: for one instant the
             pointer still names a revision whose authorisation has just been
             withdrawn.  It never arises when the withdrawal is grouped, which
             is the price the optimiser weighs.
``RECOVER``  a crash at a boundary, followed by recovery.  Crash points exist at
             every step, including the interior of an adopted group; a crash
             there rolls the whole group back, so only the group-start image is
             durable.
``REBOOT``   an update that runs after a recovery: the schedule continues for
             the next scheduling unit from the recovered image.  Crashing again
             inside that update is explored to a configurable depth
             (``recovery_depth``), so "the next update after a recovery" is
             itself checked against its crashes.
``FINAL``    the terminal state of a schedule.

Constraints, always evaluated in this order so the first violation at an
observation is unambiguous and the witness deterministic:

``isolation``   a reader resolving the committed version must be able to take
                every resolved field from one and the same live failure domain,
                each with a digest-checked copy.  Otherwise it must mix
                replicas, i.e. read a torn revision.
``withdrawal``  the committed version's claim must not be revoked, a withdrawn
                candidate must never be committed, and audit receipts once
                durable must not disappear.
``recovery``    the committed revision must be served by enough live failure
                domains: ``min_served`` with no fault, one fewer per failed
                domain, never below one.
``rollback``    no action may destroy the last copy of a block a legal rollback
                target still references, and if the committed claim is revoked a
                served authorised ancestor must exist.

A legal rollback target is structural: a strict ancestor, named by the durable
commit log, of a version whose claim is not revoked and which has not been
withdrawn.  Servability never shrinks the obligation, which is what makes
destroying the copies a violation rather than a way to escape it.

Witness
-------
The witness is the violation with the shortest replayable history; ties break
canonically by (schedule id, boundary, order, constraint rank).  ``history`` is
a replayable list of atomic steps.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .engine import PH_REVOKE, Engine, State, Step, Unit
from .layout import (
    Geometry,
    missing_blocks,
    required_servers,
    retention_targets,
    serving_domains,
    valid_index,
)
from .model import Board
from .state import (
    CONSTRAINTS,
    FINAL,
    RANK,
    READ,
    REBOOT,
    RECOVER,
    RESTART,
    Image,
    revision_view,
)

#: instantaneous observations, in advertised order
POINT_KINDS = (READ, RESTART, RECOVER, REBOOT, FINAL)


@dataclass(frozen=True, slots=True)
class Violation:
    constraint: str
    observation: str
    kind: str
    detail: str
    history: tuple[str, ...]
    schedule: str
    boundary: int
    order: int
    fault: tuple[str, ...] = ()

    @property
    def depth(self) -> int:
        return len(self.history)

    def sort_key(self) -> tuple:
        return (self.depth, self.schedule, self.boundary, self.order, RANK[self.constraint])

    def render(self) -> str:
        f = f" fault={list(self.fault)}" if self.fault else ""
        return (
            f"[{self.constraint}] {self.observation} "
            f"(schedule {self.schedule}, boundary {self.boundary}){f}: {self.detail}"
        )

    def to_json(self) -> dict:
        return {
            "constraint": self.constraint,
            "observation": self.observation,
            "kind": self.kind,
            "schedule": self.schedule,
            "boundary": self.boundary,
            "history_depth": self.depth,
            "fault": list(self.fault),
            "detail": self.detail,
            "history": list(self.history),
        }


@dataclass(frozen=True, slots=True)
class CheckResult:
    ok: bool
    observations: int
    violations: tuple[Violation, ...]
    witness: Violation | None
    log: tuple[dict, ...]

    def counts(self) -> dict[str, int]:
        out = {name: 0 for name in CONSTRAINTS}
        for v in self.violations:
            out[v.constraint] = out.get(v.constraint, 0) + 1
        return out

    def to_json(self, *, include_log: bool = False, limit: int = 24) -> dict:
        out = {
            "ok": self.ok,
            "observations": self.observations,
            "violation_count": len(self.violations),
            "by_constraint": self.counts(),
            "violations": [v.to_json() for v in self.violations[:limit]],
            "witness": self.witness.to_json() if self.witness else None,
        }
        if include_log:
            out["log"] = list(self.log)
        return out


def _tag(kind: str) -> str:
    return {READ: "R", RESTART: "S", RECOVER: "C", REBOOT: "N", FINAL: "F"}.get(kind, kind[:1])


class Checker:
    """Runs every admissible schedule and every allowed crash point."""

    def __init__(self, board: Board, engine: Engine | None = None):
        self.board = board
        self.engine = engine or Engine(board)
        self.geo: dict[str, Geometry] = self.engine.geo
        self._adopted: frozenset[str] = frozenset()

    # ------------------------------------------------------------------
    # constraint families
    # ------------------------------------------------------------------
    def _isolation(self, image: Image, down: frozenset[str]) -> str | None:
        b = self.board
        ptr = image.pointer
        if ptr is None:
            return (
                "the image names no committed revision; a reader resolves nothing, and clearing "
                "the image is not a permitted way to satisfy the constraints"
            )
        view = revision_view(b, ptr)
        assert view is not None
        index = valid_index(image)
        live = [d for d in b.domains if d not in down]
        complete = [
            dom for dom in live if all(dom in index.get(blk, {}) for _ns, blk in view.fields)
        ]
        if complete:
            return None
        missing = [
            f"{ns}->{blk}"
            for ns, blk in view.fields
            if not any(d in index.get(blk, {}) for d in live)
        ]
        return (
            f"committed {ptr} resolves {len(view.fields)} field(s) but no single live failure "
            f"domain ({live}) holds a digest-checked copy of all of them "
            f"(fields with no live copy at all: {sorted(missing) if missing else 'none'}); "
            "a reader would have to mix replicas, i.e. read a torn revision"
        )

    def _withdrawal(
        self, image: Image, prior_receipts: frozenset[tuple[str, str, str]]
    ) -> str | None:
        b = self.board
        ptr = image.pointer
        if ptr is not None:
            claim = b.versions[ptr].claim
            if claim in image.revoked:
                return (
                    f"committed {ptr} still carries revoked claim {claim!r}: the pointer was not "
                    "re-enabled after the withdrawal"
                )
            owners = sorted(c for c in image.withdrawn if b.candidates[c].version == ptr)
            if owners:
                return f"committed {ptr} is the version of withdrawn candidate(s) {owners}"
        lost = prior_receipts - set(image.receipts)
        if lost:
            return f"audit receipt(s) {sorted(lost)} were erased; receipts are append-only"
        return None

    def _recovery(self, image: Image, down: frozenset[str]) -> str | None:
        b = self.board
        ptr = image.pointer
        if ptr is None:
            return "no committed revision survives the crash"
        need = required_servers(b, down)
        served = self.engine.serving(image, ptr, down)
        if len(served) < need:
            miss = missing_blocks(b, self.geo, image, ptr, down=down)
            return (
                f"committed {ptr} is served by {len(served)}:{list(served)} live domain(s), "
                f"below the {need} required with {sorted(down) or 'no'} failed domain(s); "
                f"unserved blocks {list(miss)}"
            )
        return None

    def _rollback(self, image: Image, down: frozenset[str]) -> str | None:
        b = self.board
        ptr = image.pointer
        index = valid_index(image)
        lost: set[str] = set()
        for t in retention_targets(b, image):
            for e in self.geo[t].manifest:
                if e.block not in index:
                    lost.add(f"{e.block} (referenced by {t})")
        if lost:
            return (
                "block copies were destroyed while the committed revision or a legal rollback "
                f"target still references them: {sorted(lost)}"
            )
        if ptr is not None and b.versions[ptr].claim in image.revoked:
            allowed = [
                anc
                for anc in b.version_chain(ptr)[1:]
                if b.versions[anc].claim not in image.revoked
                and serving_domains(b, self.geo, image, anc, down=down)
            ]
            if not allowed:
                return (
                    f"committed {ptr} lost claim {b.versions[ptr].claim!r} and no authorised "
                    "ancestor remains served: history cannot legally be re-enabled"
                )
        return None

    # ------------------------------------------------------------------
    def _evaluate(
        self,
        *,
        image: Image,
        down: frozenset[str],
        prior_receipts: frozenset[tuple[str, str, str]],
        hist: tuple[str, ...],
        obs_id: str,
        kind: str,
        schedule: str,
        boundary: int,
        order: int,
        fault: tuple[str, ...],
        out_violations: list[Violation],
        out_log: list[dict],
        collect_log: bool = True,
    ) -> None:
        problem = self._isolation(image, down)
        constraint = "isolation"
        if problem is None:
            problem = self._withdrawal(image, prior_receipts)
            constraint = "withdrawal"
        if problem is None:
            problem = self._recovery(image, down)
            constraint = "recovery"
        if problem is None:
            problem = self._rollback(image, down)
            constraint = "rollback"

        if problem is not None:
            out_violations.append(
                Violation(
                    constraint=constraint,
                    observation=obs_id,
                    kind=kind,
                    detail=problem,
                    history=hist,
                    schedule=schedule,
                    boundary=boundary,
                    order=order,
                    fault=fault,
                )
            )
        if collect_log:
            out_log.append(
                {
                    "id": obs_id,
                    "kind": kind,
                    "schedule": schedule,
                    "boundary": boundary,
                    "fault": list(fault),
                    "pointer": image.pointer,
                    "served": (
                        list(self.engine.serving(image, image.pointer, down))
                        if image.pointer is not None
                        else []
                    ),
                    "need": required_servers(self.board, down),
                    "down": sorted(down),
                    "withdrawn": list(image.withdrawn),
                    "revoked": list(image.revoked),
                    "receipts": len(image.receipts),
                    "cells": len(image.data),
                    "verdict": constraint if problem is not None else "ok",
                    **({"detail": problem} if problem is not None else {}),
                }
            )

    # ------------------------------------------------------------------
    def _units(
        self, order: Sequence[str], adopted: frozenset[str]
    ) -> list[tuple[tuple[str, ...], str | None]]:
        b = self.board
        out: list[tuple[tuple[str, ...], str | None]] = []
        seq = list(order)
        i = 0
        while i < len(seq):
            oid = seq[i]
            gid = b.group_of.get(oid)
            if gid is not None and gid in adopted:
                members = tuple(o for o in seq if o in b.groups[gid].ops)
                out.append((members, gid))
                i += len(members)
            else:
                out.append(((oid,), None))
                i += 1
        return out

    # ------------------------------------------------------------------
    def check(
        self,
        *,
        adopted: frozenset[str] = frozenset(),
        fault_options: Sequence[tuple[str, ...]] | None = None,
        schedules: Sequence | None = None,
        recovery_depth: int = 2,
    ) -> CheckResult:
        b = self.board
        if fault_options is None:
            fault_options = [()] + [(d,) for d in b.fault_menu]
        schedules = schedules if schedules is not None else b.schedules
        self._adopted = adopted

        self._violations: list[Violation] = []
        self._log: list[dict] = []
        self._seen: set[tuple] = set()
        self._count = 0

        initial = self.engine.initial_state()
        self._count += 1
        self._evaluate(
            image=initial.image,
            down=initial.down,
            prior_receipts=frozenset(),
            hist=(),
            obs_id="INIT.R",
            kind=READ,
            schedule="INIT",
            boundary=-1,
            order=0,
            fault=(),
            out_violations=self._violations,
            out_log=self._log,
        )
        if self._violations:
            self._violations.sort(key=lambda v: v.sort_key())
            return CheckResult(
                False, self._count, tuple(self._violations), self._violations[0], tuple(self._log)
            )

        for sched in schedules:
            units = self._units(sched.order, adopted)
            self._explore(
                sched_id=sched.id,
                units=units,
                unit_index=0,
                state=initial,
                hist=(),
                depth=recovery_depth,
                fault_options=fault_options,
                order=0,
                receipts=frozenset(),
            )

        self._violations.sort(key=lambda v: v.sort_key())
        witness = self._violations[0] if self._violations else None
        return CheckResult(
            ok=not self._violations,
            observations=self._count,
            violations=tuple(self._violations),
            witness=witness,
            log=tuple(self._log),
        )

    # ------------------------------------------------------------------
    def _explore(
        self,
        *,
        sched_id: str,
        units: Sequence[tuple[tuple[str, ...], str | None]],
        unit_index: int,
        state: State,
        hist: tuple[str, ...],
        depth: int,
        fault_options: Sequence[tuple[str, ...]],
        order: int,
        receipts: frozenset[tuple[str, str, str]],
    ) -> None:
        """Execute units from ``unit_index``: observe each, branch on crashes."""
        for ui in range(unit_index, len(units)):
            ops, group = units[ui]
            steps = self.engine.unit_steps(state, ops, group)
            if not steps:
                continue
            grouped = group is not None and len(steps) > 1
            for j, step in enumerate(steps):
                visible = (not grouped) or j == len(steps) - 1
                current = receipts | frozenset(step.image.receipts)
                hist2 = hist + (step.detail,)

                if visible:
                    self._count += 1
                    if ui == len(units) - 1 and j == len(steps) - 1:
                        kind = FINAL
                    elif step.phase == PH_REVOKE:
                        kind = RESTART
                    else:
                        kind = READ if order == 0 else REBOOT
                    self._evaluate(
                        image=step.image,
                        down=step.down,
                        prior_receipts=current,
                        hist=hist2,
                        obs_id=f"{sched_id}.{_tag(kind)}{ui:03d}.{j:02d}/{order}",
                        kind=kind,
                        schedule=sched_id,
                        boundary=ui,
                        order=order * 100 + j,
                        fault=(),
                        out_violations=self._violations,
                        out_log=self._log,
                    )
                receipts = current

                # ---- a crash right after this step ----------------------
                if depth <= 0:
                    continue
                options = fault_options if not step.down else [()]
                for fidx, fault in enumerate(options):
                    crash_down = frozenset(step.down | set(fault))
                    rec = self.engine.recover(step.recover_image, crash_down)
                    rid = f"{sched_id}.{_tag(RECOVER)}{ui:03d}.{j:02d}/{order}.{fidx}"
                    self._count += 1
                    # a crash inside an adopted group rolled the whole group
                    # back: only the group-start image is durable
                    done = state.done if (grouped and j != len(steps) - 1) else step.done
                    durable_receipts = frozenset(step.recover_image.receipts)
                    prior = receipts & durable_receipts
                    if not rec.ok:
                        self._log.append(
                            {
                                "id": rid,
                                "kind": RECOVER,
                                "schedule": sched_id,
                                "boundary": ui,
                                "fault": list(fault),
                                "pointer": step.recover_image.pointer,
                                "down": sorted(crash_down),
                                "verdict": rec.constraint or "recovery",
                                "detail": rec.detail or rec.reason,
                            }
                        )
                        self._violations.append(
                            Violation(
                                constraint=rec.constraint or "recovery",
                                observation=rid,
                                kind=RECOVER,
                                detail=rec.detail or rec.reason,
                                history=hist2,
                                schedule=sched_id,
                                boundary=ui,
                                order=order * 100 + 10 + fidx,
                                fault=fault,
                            )
                        )
                        continue
                    self._evaluate(
                        image=rec.image,
                        down=crash_down,
                        prior_receipts=prior,
                        hist=hist2 + (f"crash; recovery: {rec.reason}",),
                        obs_id=rid,
                        kind=RECOVER,
                        schedule=sched_id,
                        boundary=ui,
                        order=order * 100 + 10 + fidx,
                        fault=fault,
                        out_violations=self._violations,
                        out_log=self._log,
                    )
                    # ---- the next update after the recovery -------------
                    if ui + 1 < len(units):
                        self._explore(
                            sched_id=sched_id,
                            units=units,
                            unit_index=ui + 1,
                            state=State(rec.image, crash_down, done),
                            hist=hist2 + (
                                f"recovered; the next update runs {list(units[ui + 1][0])}",
                            ),
                            depth=depth - 1,
                            fault_options=fault_options,
                            order=order + 1,
                            receipts=prior,
                        )
            state = State(steps[-1].image, steps[-1].down, steps[-1].done)


# --------------------------------------------------------------------------
# liveness
# --------------------------------------------------------------------------

def pointer_trail(units: list[Unit]) -> list[str]:
    """Versions the pointer actually takes during a run, in order."""
    out: list[str] = []
    for unit in units:
        for step in unit.steps:
            ptr = step.image.pointer
            if ptr is not None and (not out or out[-1] != ptr):
                out.append(ptr)
    return out


def liveness(board: Board, engine: Engine, adopted: frozenset[str] = frozenset()) -> dict:
    """Every marked candidate must reach the pointer on a fault-free run.

    A run only counts when the candidate has not been withdrawn before it would
    commit, so "buy safety by cancelling publication" is visibly rejected.  The
    requirement is existential over schedules, as the task states, and the
    witness schedule is reported.
    """
    results: dict[str, dict] = {}
    for cid in board.marked:
        cand = board.candidates[cid]
        published_in: list[str] = []
        considered: list[str] = []
        withheld: list[str] = []
        for sched in board.schedules:
            order = list(sched.order)
            pub = [o for o in order if board.ops[o].kind == "publish" and board.ops[o].candidate == cid]
            wd = [o for o in order if board.ops[o].kind == "withdraw" and board.ops[o].candidate == cid]
            if not pub:
                continue
            if wd and order.index(wd[0]) < order.index(pub[0]):
                withheld.append(sched.id)
                continue
            considered.append(sched.id)
            units = engine.run(order, adopted)
            if cand.version in pointer_trail(units):
                published_in.append(sched.id)
        results[cid] = {
            "version": cand.version,
            "satisfied": bool(published_in),
            "published_in": published_in,
            "considered_schedules": considered,
            "withdrawn_first": withheld,
        }
    return results
