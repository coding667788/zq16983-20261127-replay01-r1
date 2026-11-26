"""Parsing and static validation of a branchpublish board.

A board is immutable for the whole run.  Nothing the verifier does may invent a
version, a block, a failure domain, a receipt or an authorisation that is not
registered here.

Vocabulary
----------
domain        an independent failure domain (a copy holder)
block         immutable content; ``id -> digest`` is a registry fact
version       ``id`` + ``parent`` + ``claim`` (authorisation) + partial
              ``fields`` (namespace -> block).  Namespaces a version omits are
              inherited from the nearest ancestor that defines them.
candidate     a proposal to publish exactly one version: an ordered list of
              block writes onto (domain, replica) cells plus the domains whose
              manifest is to be persisted.  Two candidates may reuse a cell --
              that is how a published copy can be destroyed.
op            a maintenance action: publish / withdraw / fail-domain /
              repair-domain / gc
group         an optional atomic boundary over a contiguous run of ops
schedule      one admissible total order of the ops
fault menu    failure domains that may be injected at a crash point
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .digest import digest_ok
from .errors import SpecError

OP_KINDS = ("publish", "withdraw", "fail-domain", "repair-domain", "gc")
GC_SCOPES = ("reachable", "committed")

MAX_OPS = 18
MAX_GROUPS = 8

# --------------------------------------------------------------------------
# checked-access helpers
# --------------------------------------------------------------------------


def _obj(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SpecError("type", "expected an object", where)
    return value


def _arr(value: Any, where: str, what: str) -> list:
    if not isinstance(value, list):
        raise SpecError("type", f"{what} must be an array", where)
    return value


def _text(raw: Mapping[str, Any], key: str, where: str, *, optional: bool = False) -> str | None:
    if key not in raw or raw[key] is None:
        if optional:
            return None
        raise SpecError("field-missing", f"required field {key!r} is absent", where)
    val = raw[key]
    if not isinstance(val, str):
        raise SpecError("type", f"{key!r} must be a string", where)
    if not val:
        raise SpecError("value", f"{key!r} must not be empty", where)
    return val


def _int(raw: Mapping[str, Any], key: str, where: str) -> int:
    if key not in raw:
        raise SpecError("field-missing", f"required field {key!r} is absent", where)
    val = raw[key]
    if isinstance(val, bool) or not isinstance(val, int):
        raise SpecError("type", f"{key!r} must be an integer", where)
    return int(val)


# --------------------------------------------------------------------------
# frozen model
# --------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Block:
    id: str
    digest: str
    domains: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Write:
    domain: str
    replica: str
    block: str

    @property
    def cell(self) -> tuple[str, str]:
        return (self.domain, self.replica)

    def render(self) -> str:
        return f"{self.domain}/{self.replica}={self.block}"


@dataclass(frozen=True, slots=True)
class Version:
    id: str
    parent: str | None
    claim: str
    fields: tuple[tuple[str, str], ...]   # sorted (namespace, block id)


@dataclass(frozen=True, slots=True)
class Candidate:
    id: str
    version: str
    writes: tuple[Write, ...]
    manifest_domains: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Op:
    id: str
    kind: str
    candidate: str | None = None
    domain: str | None = None

    def render(self) -> str:
        if self.kind == "publish":
            return f"publish({self.candidate})"
        if self.kind == "withdraw":
            return f"withdraw({self.candidate})"
        if self.kind == "gc":
            return "gc()"
        return f"{self.kind}({self.domain})"


@dataclass(frozen=True, slots=True)
class Group:
    id: str
    ops: tuple[str, ...]
    cost: int


@dataclass(frozen=True, slots=True)
class Schedule:
    id: str
    order: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Board:
    case_id: str
    description: str
    domains: tuple[str, ...]
    blocks: dict[str, Block]
    versions: dict[str, Version]
    candidates: dict[str, Candidate]
    ops: dict[str, Op]
    op_order: tuple[str, ...]
    groups: dict[str, Group]
    group_of: dict[str, str]
    marked: tuple[str, ...]
    schedules: tuple[Schedule, ...]
    fault_menu: tuple[str, ...]
    gc_scope: str
    initial_version: str
    initial_cells: tuple[tuple[str, str, str], ...]   # (domain, replica, block)
    min_served: int
    source: dict[str, Any] = field(default_factory=dict, repr=False)

    # -- child views -------------------------------------------------------
    def candidate_claim(self, cid: str) -> str:
        return self.versions[self.candidates[cid].version].claim

    def version_chain(self, vid: str) -> list[str]:
        """Version ids from ``vid`` up to the root, nearest first."""
        out: list[str] = []
        seen: set[str] = set()
        cur: str | None = vid
        while cur is not None:
            if cur in seen:
                raise SpecError("version-chain-cycle", f"parent chain of {vid!r} is cyclic")
            v = self.versions.get(cur)
            if v is None:
                raise SpecError("version-unknown", f"version {cur!r} is not registered")
            seen.add(cur)
            out.append(cur)
            cur = v.parent
        return out

    def resolved_view(self, vid: str) -> tuple[tuple[str, str], ...]:
        """Flatten ``vid`` along its parent chain; the nearest version wins."""
        fields: dict[str, str] = {}
        for v in self.version_chain(vid):
            for ns, blk in self.versions[v].fields:
                fields.setdefault(ns, blk)
        return tuple(sorted(fields.items()))

    def claim_of(self, vid: str) -> str:
        return self.versions[vid].claim

    def candidates_for(self, vid: str) -> tuple[str, ...]:
        return tuple(sorted(c for c, cand in self.candidates.items() if cand.version == vid))


# --------------------------------------------------------------------------
# parse
# --------------------------------------------------------------------------

def parse_board(doc: Any) -> Board:
    doc = _obj(doc, "$")
    case_id = _text(doc, "case_id", "$")
    description = doc.get("description", "")
    if not isinstance(description, str):
        raise SpecError("type", "'description' must be a string", "$")

    # ---- domains ---------------------------------------------------------
    raw_domains = _arr(doc.get("domains"), "$.domains", "'domains'")
    if len(raw_domains) < 2:
        raise SpecError(
            "domains",
            "'domains' must name at least two failure domains; a single domain can never "
            "satisfy the dual-domain publication rule",
            "$.domains",
        )
    domains: list[str] = []
    for i, d in enumerate(raw_domains):
        if not isinstance(d, str) or not d:
            raise SpecError("type", f"domains[{i}] must be a non-empty string", "$.domains")
        if d in domains:
            raise SpecError("domains", f"failure domain {d!r} is listed twice", "$.domains")
        domains.append(d)
    dset = set(domains)

    # ---- blocks ----------------------------------------------------------
    raw_blocks = _arr(doc.get("blocks"), "$.blocks", "'blocks'")
    if not raw_blocks:
        raise SpecError("blocks", "'blocks' must not be empty", "$.blocks")
    blocks: dict[str, Block] = {}
    by_digest: dict[str, str] = {}
    for i, item in enumerate(raw_blocks):
        where = f"$.blocks[{i}]"
        item = _obj(item, where)
        bid = _text(item, "id", where)
        digest = _text(item, "digest", where)
        if not digest_ok(digest):
            raise SpecError(
                "digest-format",
                f"block {bid!r} digest must be 'sha256:' followed by 64 lowercase hex digits",
                where,
            )
        if bid in blocks:
            raise SpecError("duplicate", f"block id {bid!r} is registered twice", where)
        raw_d = _arr(item.get("domains"), where, "'domains'")
        if not raw_d:
            raise SpecError("domains", f"block {bid!r} declares no copy domain", where)
        copy_domains: list[str] = []
        for d in raw_d:
            if not isinstance(d, str) or d not in dset:
                raise SpecError(
                    "domain-unknown",
                    f"block {bid!r} names unregistered failure domain {d!r}",
                    where,
                )
            if d in copy_domains:
                raise SpecError("domains", f"block {bid!r} has two copies in {d!r}", where)
            copy_domains.append(d)
        blocks[bid] = Block(bid, digest, tuple(copy_domains))
    for b in blocks.values():
        if b.digest in by_digest:
            raise SpecError(
                "duplicate",
                f"blocks {by_digest[b.digest]!r} and {b.id!r} share a digest; a digest "
                "identifies exactly one immutable block",
                "$.blocks",
            )
        by_digest[b.digest] = b.id

    # ---- versions --------------------------------------------------------
    raw_versions = _arr(doc.get("versions"), "$.versions", "'versions'")
    if not raw_versions:
        raise SpecError("versions", "'versions' must not be empty", "$.versions")
    versions: dict[str, Version] = {}
    for i, item in enumerate(raw_versions):
        where = f"$.versions[{i}]"
        item = _obj(item, where)
        vid = _text(item, "id", where)
        parent = _text(item, "parent", where, optional=True)
        claim = _text(item, "claim", where)
        if vid in versions:
            raise SpecError("duplicate", f"version id {vid!r} is registered twice", where)
        raw_fields = _obj(item.get("fields"), where)
        fields: dict[str, str] = {}
        for ns, blk in raw_fields.items():
            if not isinstance(ns, str) or not ns:
                raise SpecError("type", "namespace names must be non-empty strings", where)
            if not isinstance(blk, str) or blk not in blocks:
                raise SpecError(
                    "block-unknown", f"namespace {ns!r} names unregistered block {blk!r}", where
                )
            fields[ns] = blk
        versions[vid] = Version(vid, parent, claim, tuple(sorted(fields.items())))

    for vid, v in versions.items():
        if v.parent is not None and v.parent not in versions:
            raise SpecError(
                "version-unknown",
                f"version {vid!r} names unregistered parent {v.parent!r}",
                "$.versions",
            )
        if v.parent is None and not v.fields:
            raise SpecError(
                "version", f"root version {vid!r} must define at least one field", "$.versions"
            )
        chain: set[str] = set()
        cur: str | None = vid
        while cur is not None:
            if cur in chain:
                raise SpecError(
                    "version-chain-cycle", f"parent chain of {vid!r} is cyclic", "$.versions"
                )
            chain.add(cur)
            cur = versions[cur].parent

    # ---- candidates ------------------------------------------------------
    raw_cands = _arr(doc.get("candidates"), "$.candidates", "'candidates'")
    if not raw_cands:
        raise SpecError("candidates", "'candidates' must not be empty", "$.candidates")
    candidates: dict[str, Candidate] = {}
    for i, item in enumerate(raw_cands):
        where = f"$.candidates[{i}]"
        item = _obj(item, where)
        cid = _text(item, "id", where)
        ver = _text(item, "version", where)
        if cid in candidates:
            raise SpecError("duplicate", f"candidate id {cid!r} is registered twice", where)
        if ver not in versions:
            raise SpecError(
                "version-unknown", f"candidate {cid!r} targets unregistered version {ver!r}", where
            )

        seq = _arr(item.get("writes"), f"{where}.writes", "'writes'")
        if not seq:
            raise SpecError("candidate", f"candidate {cid!r} has no block writes", where)
        writes: list[Write] = []
        occupied: dict[tuple[str, str], str] = {}
        for j, w in enumerate(seq):
            cw = f"{where}.writes[{j}]"
            w = _obj(w, cw)
            dom = _text(w, "domain", cw)
            rep = _text(w, "replica", cw)
            blk = _text(w, "block", cw)
            if dom not in dset:
                raise SpecError("domain-unknown", f"write targets unregistered domain {dom!r}", cw)
            if blk not in blocks:
                raise SpecError("block-unknown", f"write names unregistered block {blk!r}", cw)
            if dom not in blocks[blk].domains:
                raise SpecError(
                    "copy-placement",
                    f"block {blk!r} has no registered copy in failure domain {dom!r}; a "
                    "write may not place a block outside its declared copy domains",
                    cw,
                )
            prev = occupied.get((dom, rep))
            if prev is not None and prev != blk:
                raise SpecError(
                    "coordinate",
                    f"candidate {cid!r} writes two different blocks to cell ({dom!r},{rep!r})",
                    cw,
                )
            occupied[(dom, rep)] = blk
            writes.append(Write(dom, rep, blk))

        raw_md = item.get("manifest_domains")
        if raw_md is None:
            mdom = tuple(sorted({w.domain for w in writes}))
        else:
            seen_md: list[str] = []
            for d in _arr(raw_md, f"{where}.manifest_domains", "'manifest_domains'"):
                if not isinstance(d, str) or d not in dset:
                    raise SpecError(
                        "domain-unknown", f"manifest domain {d!r} is not registered", where
                    )
                if d in seen_md:
                    raise SpecError("duplicate", f"manifest domain {d!r} is listed twice", where)
                seen_md.append(d)
            mdom = tuple(seen_md)
        candidates[cid] = Candidate(cid, ver, tuple(writes), mdom)

    # ---- ops -------------------------------------------------------------
    raw_ops = _arr(doc.get("ops"), "$.ops", "'ops'")
    if not raw_ops:
        raise SpecError("ops", "'ops' must not be empty", "$.ops")
    if len(raw_ops) > MAX_OPS:
        raise SpecError(
            "limit", f"at most {MAX_OPS} maintenance actions are supported, got {len(raw_ops)}",
            "$.ops",
        )
    ops: dict[str, Op] = {}
    order: list[str] = []
    for i, item in enumerate(raw_ops):
        where = f"$.ops[{i}]"
        item = _obj(item, where)
        oid = _text(item, "id", where)
        kind = _text(item, "kind", where)
        if oid in ops:
            raise SpecError("duplicate", f"op id {oid!r} is registered twice", where)
        if kind not in OP_KINDS:
            raise SpecError(
                "op-kind", f"unknown op kind {kind!r}; known: {', '.join(OP_KINDS)}", where
            )
        if kind in ("publish", "withdraw"):
            target = _text(item, "candidate", where)
            if target not in candidates:
                raise SpecError(
                    "candidate-unknown",
                    f"op {oid!r} targets unregistered candidate {target!r}",
                    where,
                )
            ops[oid] = Op(oid, kind, candidate=target)
        elif kind in ("fail-domain", "repair-domain"):
            dom = _text(item, "domain", where)
            if dom not in dset:
                raise SpecError(
                    "domain-unknown", f"op {oid!r} targets unregistered domain {dom!r}", where
                )
            ops[oid] = Op(oid, kind, domain=dom)
        else:
            ops[oid] = Op(oid, kind)
        order.append(oid)

    # ---- groups ----------------------------------------------------------
    raw_groups = _arr(doc.get("groups", []), "$.groups", "'groups'")
    if len(raw_groups) > MAX_GROUPS:
        raise SpecError(
            "limit",
            f"at most {MAX_GROUPS} optional atomic groups are supported, got {len(raw_groups)}",
            "$.groups",
        )
    groups: dict[str, Group] = {}
    group_of: dict[str, str] = {}
    for i, item in enumerate(raw_groups):
        where = f"$.groups[{i}]"
        item = _obj(item, where)
        gid = _text(item, "id", where)
        if gid in groups:
            raise SpecError("duplicate", f"group id {gid!r} is registered twice", where)
        members = _arr(item.get("ops"), where, "'ops'")
        cost = _int(item, "cost", where)
        if cost < 0:
            raise SpecError("cost", f"group {gid!r} has negative cost", where)
        clean: list[str] = []
        for m in members:
            if not isinstance(m, str) or m not in ops:
                raise SpecError("op-unknown", f"group {gid!r} names unregistered op {m!r}", where)
            if m in clean:
                raise SpecError("group", f"group {gid!r} lists op {m!r} twice", where)
            if m in group_of:
                raise SpecError("group", f"op {m!r} already belongs to group {group_of[m]!r}", where)
            group_of[m] = gid
            clean.append(m)
        if not clean:
            raise SpecError("group", f"group {gid!r} is empty", where)
        groups[gid] = Group(gid, tuple(clean), cost)

    # ---- schedules -------------------------------------------------------
    raw_scheds = _arr(doc.get("schedules", []), "$.schedules", "'schedules'")
    schedules: list[Schedule] = []
    if not raw_scheds:
        schedules.append(Schedule("s0", tuple(order)))
    else:
        for i, item in enumerate(raw_scheds):
            where = f"$.schedules[{i}]"
            item = _obj(item, where)
            sid = _text(item, "id", where)
            seq = _arr(item.get("order"), where, "'order'")
            if any(s.id == sid for s in schedules):
                raise SpecError("duplicate", f"schedule id {sid!r} is registered twice", where)
            got = [str(x) for x in seq]
            if len(set(got)) != len(got):
                raise SpecError("schedule", f"schedule {sid!r} repeats an action", where)
            if sorted(got) != sorted(order):
                missing = sorted(set(order) - set(got))
                extra = sorted(set(got) - set(order))
                raise SpecError(
                    "schedule",
                    f"schedule {sid!r} is not a permutation of the maintenance actions "
                    f"(missing={missing}, extra={extra})",
                    where,
                )
            schedules.append(Schedule(sid, tuple(got)))

    # a group is an *atomic boundary over a contiguous run*: it must be
    # contiguous in every admissible schedule
    for s in schedules:
        pos = {op: i for i, op in enumerate(s.order)}
        for g in groups.values():
            ps = sorted(pos[o] for o in g.ops)
            if ps[-1] - ps[0] + 1 != len(ps):
                raise SpecError(
                    "group-contiguity",
                    f"group {g.id!r} is not contiguous in schedule {s.id!r}: {list(g.ops)}",
                    "$.schedules",
                )

    # ---- fault menu ------------------------------------------------------
    raw_faults = _arr(doc.get("fault_menu", []), "$.fault_menu", "'fault_menu'")
    fault_menu: list[str] = []
    for i, d in enumerate(raw_faults):
        if not isinstance(d, str) or d not in dset:
            raise SpecError(
                "domain-unknown", f"fault_menu[{i}] names unregistered domain {d!r}", "$.fault_menu"
            )
        if d in fault_menu:
            raise SpecError("fault_menu", f"failure domain {d!r} is listed twice", "$.fault_menu")
        fault_menu.append(d)

    # ---- gc scope / min served ------------------------------------------
    gc_scope = doc.get("gc_scope", "reachable")
    if gc_scope not in GC_SCOPES:
        raise SpecError("gc-scope", f"gc_scope must be one of {GC_SCOPES}", "$.gc_scope")

    min_served = doc.get("min_served", 2)
    if isinstance(min_served, bool) or not isinstance(min_served, int) or min_served < 2:
        raise SpecError(
            "min-served",
            "min_served must be an integer >= 2: publication requires at least two distinct "
            "failure domains (lowering it would be a way to buy safety by weakening the rule)",
            "$.min_served",
        )
    if min_served > len(domains):
        raise SpecError(
            "min-served", "min_served exceeds the number of registered failure domains", "$.min_served"
        )

    # ---- initial image ---------------------------------------------------
    initial = doc.get("initial")
    initial = _obj(initial, "$.initial") if initial is not None else {}
    initial_version = _text(initial, "version", "$.initial")
    if initial_version not in versions:
        raise SpecError(
            "version-unknown",
            f"initial.version names unregistered version {initial_version!r}",
            "$.initial",
        )
    if initial_version != versions[initial_version].id:
        raise SpecError("version", "initial.version is not a registered version", "$.initial")

    raw_cells = initial.get("cells")
    cells: list[tuple[str, str, str]] = []
    if raw_cells is None:
        # default layout: each resolved block gets its own replica slot in every
        # registered copy domain, so two blocks never collide in one cell
        view = _flatten(versions, initial_version)
        for blk in sorted({b for _ns, b in view}):
            for d in blocks[blk].domains:
                cells.append((d, f"base-{blk}", blk))
    else:
        for i, c in enumerate(_arr(raw_cells, "$.initial.cells", "'cells'")):
            cw = f"$.initial.cells[{i}]"
            c = _obj(c, cw)
            dom = _text(c, "domain", cw)
            rep = _text(c, "replica", cw)
            blk = _text(c, "block", cw)
            if dom not in dset:
                raise SpecError("domain-unknown", f"initial cell names domain {dom!r}", cw)
            if blk not in blocks:
                raise SpecError("block-unknown", f"initial cell names block {blk!r}", cw)
            cells.append((dom, rep, blk))
    seen_cells: dict[tuple[str, str], str] = {}
    for dom, rep, blk in cells:
        prev = seen_cells.get((dom, rep))
        if prev is not None and prev != blk:
            raise SpecError(
                "coordinate",
                f"initial image writes two different blocks to cell ({dom!r},{rep!r})",
                "$.initial.cells",
            )
        seen_cells[(dom, rep)] = blk

    # ---- marked ----------------------------------------------------------
    raw_marked = _arr(doc.get("marked_candidates", []), "$.marked_candidates", "'marked_candidates'")
    marked: list[str] = []
    for i, m in enumerate(raw_marked):
        if not isinstance(m, str) or m not in candidates:
            raise SpecError(
                "candidate-unknown",
                f"marked_candidates[{i}] names unknown candidate {m!r}",
                "$.marked_candidates",
            )
        if m in marked:
            raise SpecError("marked", f"candidate {m!r} is marked twice", "$.marked_candidates")
        marked.append(m)

    return Board(
        case_id=case_id,
        description=description,
        domains=tuple(domains),
        blocks=blocks,
        versions=versions,
        candidates=candidates,
        ops=ops,
        op_order=tuple(order),
        groups=groups,
        group_of=group_of,
        marked=tuple(marked),
        schedules=tuple(schedules),
        fault_menu=tuple(fault_menu),
        gc_scope=gc_scope,
        initial_version=initial_version,
        initial_cells=tuple(cells),
        min_served=min_served,
        source=dict(doc),
    )


def _flatten(versions: dict[str, Version], vid: str) -> tuple[tuple[str, str], ...]:
    fields: dict[str, str] = {}
    cur: str | None = vid
    seen: set[str] = set()
    while cur is not None:
        if cur in seen:
            break
        seen.add(cur)
        v = versions[cur]
        for ns, blk in v.fields:
            fields.setdefault(ns, blk)
        cur = v.parent
    return tuple(sorted(fields.items()))
