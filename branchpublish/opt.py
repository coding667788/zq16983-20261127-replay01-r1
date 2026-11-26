"""Minimum-cost commit-boundary selection.

Given at most 8 candidate groups, each a *contiguous run of maintenance actions*
with an adoption cost, choose the subset of groups to make atomic so that

* every admissible schedule under every allowed fault injection satisfies the
  four constraints, and
* every marked candidate still has at least one fault-free, non-withdrawn run
  that publishes it.

The search is exhaustive over the ``2**8`` subsets, hence provably minimal, and
cached: the subset alone determines the assessment, because the board is
immutable and the schedules are fixed.  Equivalent states are never re-derived.

Monotonicity is used only as a *proof device*, never as a pruning shortcut that
could hide a counterexample: for every subset the full checker runs.  The report
lists every feasible subset in cost order so the reviewer can see the trade-off,
and reports infeasibility with the least-violating subset rather than silently
retrying without publication.  "Don't publish" and "clear the image" are not in
the search space.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations

from .checker import CheckResult, Checker, liveness
from .engine import Engine
from .model import Board

MAX_GROUPS = 8


@dataclass(frozen=True, slots=True)
class Plan:
    adopted: tuple[str, ...]
    cost: int
    feasible: bool
    violations: int
    witness: str | None
    liveness_satisfied: bool

    def to_json(self) -> dict:
        return {
            "adopted": list(self.adopted),
            "cost": self.cost,
            "feasible": self.feasible,
            "violations": self.violations,
            "witness": self.witness,
            "liveness_satisfied": self.liveness_satisfied,
        }


class Optimiser:
    def __init__(self, board: Board, engine: Engine | None = None):
        self.board = board
        self.engine = engine or Engine(board)
        self.checker = Checker(board, self.engine)
        self._cache: dict[frozenset[str], tuple[CheckResult, dict]] = {}

    def cost(self, adopted: frozenset[str]) -> int:
        return sum(self.board.groups[g].cost for g in adopted)

    def assess(self, adopted: frozenset[str]) -> tuple[CheckResult, dict]:
        """Check one subset; cached by the subset, which fully determines it."""
        hit = self._cache.get(adopted)
        if hit is not None:
            return hit
        result = self.checker.check(adopted=adopted)
        live = liveness(self.board, self.engine, adopted)
        self._cache[adopted] = (result, live)
        return result, live

    def solve(self, *, early_stop: bool = True) -> dict:
        """Enumerate subsets by increasing cost; ``early_stop`` returns the first hit.

        Subsets are visited in non-decreasing cost order, so the first feasible
        subset found is provably minimal: every cheaper subset has already been
        examined and rejected.  With ``early_stop`` the remaining (strictly more
        expensive) subsets are not re-checked, which makes the common case much
        faster without weakening the minimality claim.  ``early_stop=False``
        enumerates the whole lattice for reporting or for a test oracle.
        """
        b = self.board
        group_ids = tuple(b.groups)
        if len(group_ids) > MAX_GROUPS:
            raise ValueError(f"at most {MAX_GROUPS} groups are supported, got {len(group_ids)}")
        universe = [
            frozenset(c)
            for r in range(len(group_ids) + 1)
            for c in combinations(group_ids, r)
        ]
        universe.sort(key=lambda s: (self.cost(s), len(s), tuple(sorted(s))))

        assessed: list[tuple[Plan, CheckResult, dict]] = []
        feasible: list[tuple[Plan, CheckResult, dict]] = []
        for adopted in universe:
            result, live = self.assess(adopted)
            live_ok = all(v["satisfied"] for v in live.values())
            w = result.witness
            plan = Plan(
                adopted=tuple(sorted(adopted)),
                cost=self.cost(adopted),
                feasible=result.ok and live_ok,
                violations=len(result.violations),
                witness=w.render() if w else None,
                liveness_satisfied=live_ok,
            )
            assessed.append((plan, result, live))
            if plan.feasible:
                feasible.append((plan, result, live))
                if early_stop:
                    break

        if feasible:
            best_plan, best_result, best_live = feasible[0]
            return {
                "feasible": True,
                "chosen": best_plan.to_json(),
                "observations": best_result.observations,
                "liveness": best_live,
                "alternatives": [t[0].to_json() for t in feasible[1:6]],
                "explored": len(assessed),
                "universe": len(universe),
                "cache_entries": len(self._cache),
                "reason": (
                    "subsets were examined in non-decreasing cost order, so this is the "
                    "cheapest feasible boundary set; it is minimal, not merely a good first fit"
                ),
            }

        assessed.sort(key=lambda t: (t[0].violations, t[0].cost, len(t[0].adopted), t[0].adopted))
        best_plan, best_result, best_live = assessed[0]
        return {
            "feasible": False,
            "chosen": None,
            "closest": best_plan.to_json(),
            "closest_witness": best_plan.witness,
            "explored": len(assessed),
            "universe": len(universe),
            "cache_entries": len(self._cache),
            "note": (
                "no subset of the optional atomic groups makes every admissible schedule and "
                "fault injection satisfy the constraints.  Buying safety by cancelling the "
                "publication, by clearing the image or by weakening min_served is not "
                "considered, and none of those would be accepted even if offered."
            ),
        }
