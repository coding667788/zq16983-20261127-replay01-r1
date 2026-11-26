# branchpublish

Offline verification of the commit protocol used when several writers update a
safety policy.  A *policy version* is a pre-registered version id, a parent id,
an authorisation claim, and a set of fields (namespaces) that point at immutable
blocks.  Publication requires at least two distinct failure domains to hold a
complete, digest-checked manifest and the block data of the published version.
Readers must resolve one committed version; fields a version omits are looked up
along the parent chain; candidates may share read-only blocks.

`branchpublish` implements:

* a **simulator** with exactly two atomic primitives -- an atomic block write and
  an atomic version-pointer replace -- and a crash allowed between any two steps;
* a **consistency checker** that replays every admissible schedule, injects
  every allowed crash point and at most one failed failure domain from the menu,
  recovers using only the durable image and the issued receipts, and reports the
  shortest replayable history that violates a constraint;
* a **minimum-cost commit-boundary optimiser** that chooses which contiguous runs
  of maintenance actions to make atomic, so that all schedules and fault
  injections satisfy the constraints and every marked candidate still publishes;
* a **reference explorer** that enumerates all paths by brute force, used by the
  test suite as an independent oracle on small boards.

Everything is Windows-safe, Python 3.12 standard library only, and offline.

---

## 1. Quick start

```powershell
# from the repository root
python -I tools\branchpublish_cli.py check cases\case-b-clean.json
python -I tools\branchpublish_cli.py check cases\case-b-clean.json --adopt g-withdraw-c2
python -I tools\branchpublish_cli.py solve cases\case-b-clean.json
python -I tools\branchpublish_cli.py plan  cases\case-e-fork-reuse.json
python -I tools\branchpublish_cli.py replay cases\case-b-clean.json --schedule s1
python -I tools\branchpublish_cli.py normalise cases\case-c-gc-vs-rollback.json
python -I tools\run_tests.py
```

`python -I` is recommended: it ignores the current directory and
`PYTHONPATH`, so a planted `json.py` cannot hijack the import.  The launcher
`tools/branchpublish_cli.py` adds only this repository's root to `sys.path` and
then delegates to `branchpublish.cli:main`.  (You can also run
`python -m branchpublish` when the package is already importable.)

Exit codes: `0` success, `1` the board does not satisfy the constraints (or the
optimiser proves the board infeasible), `2` bad input or bad usage.  Every
command writes exactly one JSON object to stdout.

---

## 2. The board format

A board is one JSON document.  All fields below are required unless marked
optional.  Unknown extra keys are ignored.

```jsonc
{
  "case_id": "case-b-clean",
  "description": "free text",

  "domains": ["d1", "d2", "d3"],          // at least two failure domains

  "blocks": [
    {
      "id": "b-core",
      "digest": "sha256:<64 lowercase hex>",
      "domains": ["d1", "d2", "d3"]       // registered copy domains
    }
  ],

  "versions": [
    {
      "id": "v0",
      "parent": null,                     // or another version id
      "claim": "policy-2024",             // authorisation claim
      "fields": {"core": "b-core"}        // namespace -> block id (may be partial)
    }
  ],

  "candidates": [
    {
      "id": "c1",
      "version": "v1",                    // exactly one version per candidate
      "writes": [                         // ordered; each is a block write onto a cell
        {"domain": "d1", "replica": "a", "block": "b-rule-a"}
      ],
      "manifest_domains": ["d1", "d2"]    // optional; defaults to the write domains
    }
  ],

  "ops": [                                // at most 18 maintenance actions
    {"id": "op1", "kind": "publish",       "candidate": "c1"},
    {"id": "op2", "kind": "withdraw",      "candidate": "c1"},
    {"id": "op3", "kind": "fail-domain",   "domain": "d3"},
    {"id": "op4", "kind": "repair-domain", "domain": "d3"},
    {"id": "op5", "kind": "gc"}
  ],

  "groups": [                             // at most 8 optional atomic boundaries
    {"id": "g-withdraw-c1", "ops": ["op2"], "cost": 3}
  ],

  "schedules": [                          // optional; defaults to op registration order
    {"id": "s1", "order": ["op1", "op2", "op3", "op4", "op5"]}
  ],

  "fault_menu": ["d1", "d2"],             // failure domains that may be injected
  "min_served": 2,                        // >= 2; publication strength
  "gc_scope": "reachable",                // or "committed" (the naive policy)

  "initial": {                            // the durable image a run starts from
    "version": "v0",
    "cells": [                            // optional; default layout if omitted
      {"domain": "d1", "replica": "base-b-core", "block": "b-core"}
    ]
  },

  "marked_candidates": ["c1"]             // must publish on some fault-free run
}
```

### Static rules (checked before anything runs)

| Rule | Code |
| --- | --- |
| at least two failure domains | `domains` |
| `min_served` is an integer `>= 2` and `<= len(domains)` | `min-served` |
| every referenced domain and block exists | `domain-unknown`, `block-unknown` |
| block digests are `sha256:` + 64 lowercase hex, and distinct | `digest-format`, `duplicate` |
| a write may only target a domain in the block's registered copy set | `copy-placement` |
| one candidate may not write two different blocks to one cell | `coordinate` |
| parent chains are acyclic and rooted | `version-chain-cycle`, `version-unknown` |
| at most 18 actions, at most 8 groups | `limit` |
| schedules are permutations of the registered actions | `schedule` |
| a group is contiguous in every admissible schedule | `group-contiguity` |
| `gc_scope` is `reachable` or `committed` | `gc-scope` |

---

## 3. Protocol model

### 3.1 Publish

```
begin
for each write cell:      atomic block write           (fails if the domain is down)
for each manifest domain: flush manifest digest entries
verify                    >= min_served live domains serve the version?
if not:                   HELD  -- the pointer does not move
if yes:                   atomic pointer replace, then release superseded copies
```

A version is committed only when it is fully served **with no fault injected**.
Moving the pointer to a revision that relies on a fault being ignored would be a
torn read, so the update is held instead.  A held marked candidate fails
liveness: the verifier refuses to count "never published" as safety.

### 3.2 Withdraw

```
append an audit receipt                 atomic, never erased
revoke the claim of c.version           atomic
if the pointer names a version under that claim:
    atomic pointer replace to the nearest authorised ancestor still served
```

The interval between "revoke" and "re-enable" is a real, observable window: for
one instant the committed revision's authorisation has been withdrawn.  The only
way to hide it is to make the withdrawal atomic, which is what the optional
groups are for.

### 3.3 Failure domains, gc and retention

`fail-domain`/`repair-domain` toggle one domain's liveness; a failed domain
accepts no writes and serves nothing.  `gc` releases block copies that no
protected version needs.  Protection is:

* `gc_scope: "reachable"` -- every version the durable commit log has named,
  every registered candidate's version, and their ancestors, **plus** the
  committed revision;
* `gc_scope: "committed"` -- only the committed revision's own field blocks,
  which is the naive policy that `case-c` shows breaking retention.

A *legal rollback target* is defined **structurally**, from the durable commit
log, never from what happens to survive: a version the log has named (or an
ancestor of one), whose claim is not revoked and which has not been withdrawn.
That definition is what makes destroying its copies a violation rather than a
way to shrink the obligation.

### 3.4 Recovery

Recovery is a pure function of the durable image and the receipts, and may read
nothing else:

1. if the pointer is `None`, fail -- clearing the image is not an escape;
2. if the committed revision's claim is revoked, re-enable the nearest
   authorised ancestor that is still fully served and record a rollback receipt;
   if none exists, fail with a `rollback` violation;
3. if the committed revision is no longer served, fail with an `isolation`
   violation;
4. otherwise leave the pointer alone.  A committed revision is never silently
   reverted.

---

## 4. Observations and constraints

An **observation** is one instant fully specified by the durable image, the
failed-domain set and the completed-action prefix.  Five kinds are emitted:

| Kind | When |
| --- | --- |
| `READ` | every visible atomic boundary: every step of a standalone action, only the terminal step of an adopted group |
| `RESTART` | the instant a withdrawal revokes a claim outside an atomic group |
| `RECOVER` | a crash at a boundary, followed by recovery |
| `REBOOT` | the next update after a recovery (crashes inside it are explored to `--recovery-depth`, default 2) |
| `FINAL` | the terminal state of a schedule |

Every observation is evaluated against four constraints, **in this order**, so
the first violation at an instant is unambiguous:

| Constraint | Meaning |
| --- | --- |
| `isolation` | a reader must be able to take every resolved field of the committed version from one and the same live domain, each digest-checked. Otherwise it would mix replicas, i.e. read a torn revision. |
| `withdrawal` | the committed version's claim must not be revoked, a withdrawn candidate must never be committed, and a receipt once durable must never disappear. |
| `recovery` | the committed revision must be served by enough live domains: `min_served` with no fault, one fewer per failed domain, never below one. |
| `rollback` | no action may destroy the last copy of a block a retention target references, and a committed revision that lost its claim must have a served authorised ancestor. |

### Witness

The reported witness is the violation with the **shortest replayable history**;
ties break canonically by `(schedule, boundary, order, constraint rank)`.  The
`history` array is a replayable list of atomic steps.  Every finding records the
observation state in the log: pointer, serving domains, required count, down
set, withdrawn set, revoked set, receipt count, cell count and verdict.

---

## 5. Minimum-cost commit boundaries

`groups` are the optional atomic boundaries.  `solve` enumerates **all `2**n`
subsets** (`n <= 8`), so minimality is exhaustive, and caches each subset's
assessment (the subset fully determines it because the board is immutable).
A subset is feasible only if every schedule and every fault injection satisfies
all four constraints **and** every marked candidate still publishes on a
fault-free, non-withdrawn run.  The search space deliberately excludes
"don't publish", "clear the image" and "raise the fault budget": none of those
is offered as a way to make an infeasible board look feasible.

If no subset is feasible, the report says so and names the least-violating
subset and its witness.  It never silently falls back to a weaker protocol.

---

## 6. Cases

| Case | What it shows | Expected |
| --- | --- | --- |
| `case-a-staging-overwrite` | two writers stage onto the cells holding an inherited field of the committed revision; all four constraints fire | **infeasible** under every subset |
| `case-b-clean` | disjoint write sets, one withdrawal that must be atomic | passes **iff** `g-withdraw-c2` is adopted (cost 3) |
| `case-c-gc-vs-rollback` | `gc_scope: "committed"` releases an inherited block that v1's resolution and v0 (a rollback target) still need | **infeasible** under every subset; passes with `gc_scope: "reachable"` |
| `case-d-infeasible` | v2 is a fork of v0 and rewrites v0's only copies | **infeasible** under every subset |
| `case-e-fork-reuse` | fork reuse onto fresh cells | feasible at cost 3 (`g-withdraw-c2`) |
| `case-f-image-only` | the run starts from a synthetic durable image only | fails at the `INIT` observation |

---

## 7. Package layout

```
branchpublish/
  cli.py        JSON command line
  model.py      board parsing and static validation
  digest.py     sha256 helpers
  state.py      durable image, observations, revision view
  layout.py     manifests, serving domains, retention sets
  engine.py     atomic steps, units, crash images, recovery
  checker.py    observation kinds, constraints, witness, liveness
  opt.py        minimum-cost atomic-boundary selection
  reference.py  brute-force all-path oracle for small boards
  io.py         JSON loading
  errors.py     SpecError / UsageError
tools/
  branchpublish_cli.py   -I-safe launcher
  run_tests.py           -I-safe unittest discovery
cases/                   the six boards above
tests/                   unittest suite (93 tests)
```

## 8. Testing

```powershell
python -I tools\run_tests.py
```

The suite covers parsing and every static rule, engine semantics (atomicity,
held commits, refusals, crash images, recovery, gc retention), checker
constraints and witness determinism, optimiser minimality and caching, CLI exit
codes and JSON shapes, subprocess safety against a planted `json.py`, and an
independent exhaustive reference that must agree with the engine in both
directions on the small boards.

Limits enforced by the spec: at most 18 maintenance actions and 8 candidate
atomic groups.  The reference explorer is exponential and is only used on
boards of a handful of actions.

