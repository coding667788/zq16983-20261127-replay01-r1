"""Generate a synthetic board from a seed, deterministically.

The generator is useful for stress tests and for producing additional boards
without hand-writing JSON.  It is *not* used by the verifier; it only emits a
document that :func:`branchpublish.model.parse_board` accepts.

Design constraints it obeys:

* no two blocks share a digest (the registry forbids it);
* every candidate writes only into domains where the block is registered;
* the parent chain is acyclic and rooted;
* the initial image covers the initial revision in every copy domain, in
  per-block replica slots so two blocks never collide in one cell.

A *served* revision needs every field, including inherited ones, complete in one
domain.  Because candidate ``i`` only writes its own block, a revision is only
complete where all of its ancestors' write domains are present too.  To keep
every marked candidate publishable, each candidate therefore writes its block to
every domain, in a candidate-specific replica slot (so nothing is overwritten
and no block ever loses a copy).
"""

from __future__ import annotations

import argparse
import json
import random

from .digest import make_digest


def generate(
    seed: int,
    *,
    domains: int = 3,
    versions: int = 3,
    candidates: int = 2,
    ops: int = 5,
    groups: int = 2,
) -> dict:
    rng = random.Random(seed)
    doms = [f"d{i + 1}" for i in range(domains)]

    blocks = []
    for i in range(versions + 2):
        blocks.append(
            {
                "id": f"b{i}",
                "digest": make_digest(f"seed={seed}/block={i}"),
                "domains": list(doms),
            }
        )

    vers = []
    for i in range(versions):
        fields = {}
        if i == 0:
            fields["core"] = blocks[0]["id"]
        else:
            fields[f"ns{i}"] = blocks[i]["id"]
        vers.append(
            {
                "id": f"v{i}",
                "parent": None if i == 0 else f"v{i - 1}",
                "claim": f"claim-{i}",
                "fields": fields,
            }
        )

    cands = []
    for i in range(candidates):
        target = vers[min(i + 1, len(vers) - 1)]["id"]
        blk = blocks[min(i + 1, len(blocks) - 1)]["id"]
        cands.append(
            {
                "id": f"c{i}",
                "version": target,
                "writes": [
                    {"domain": d, "replica": f"r{i}", "block": blk} for d in doms
                ],
            }
        )

    action = []
    for i in range(candidates):
        action.append({"id": f"op-pub-{i}", "kind": "publish", "candidate": f"c{i}"})
    for i in range(max(0, ops - len(action))):
        action.append({"id": f"op-gc-{i}", "kind": "gc"})
    order = [a["id"] for a in action]

    grps = []
    pool = order[: groups]
    for i, oid in enumerate(pool):
        grps.append({"id": f"g{i}", "ops": [oid], "cost": rng.randint(1, 5)})

    return {
        "case_id": f"generated-{seed}",
        "description": f"synthetic board, seed {seed}",
        "domains": doms,
        "blocks": blocks,
        "versions": vers,
        "candidates": cands,
        "ops": action,
        "groups": grps,
        "schedules": [{"id": "s0", "order": order}],
        "fault_menu": doms[:1],
        "min_served": 2,
        "gc_scope": "reachable",
        "initial": {"version": vers[0]["id"]},
        "marked_candidates": [c["id"] for c in cands],
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="branchpublish-gen", description=__doc__)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--domains", type=int, default=3)
    p.add_argument("--versions", type=int, default=3)
    p.add_argument("--candidates", type=int, default=2)
    p.add_argument("--ops", type=int, default=5)
    p.add_argument("--groups", type=int, default=2)
    p.add_argument("--out", default=None, help="write here instead of stdout")
    args = p.parse_args(argv)
    doc = generate(
        args.seed,
        domains=args.domains,
        versions=args.versions,
        candidates=args.candidates,
        ops=args.ops,
        groups=args.groups,
    )
    text = json.dumps(doc, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    else:
        print(text)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
