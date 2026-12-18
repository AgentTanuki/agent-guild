"""Count feasible allocations or give certified finite bounds, separately
from a decision about one threshold. Local integer math only. Python 3.10+.
"""
from collections import Counter, defaultdict
from itertools import product
from math import prod

if __package__:
    from . import agentguild_threshold_queries as T
else:
    import agentguild_threshold_queries as T

Q = T.Q
_check = T.A._check
VERSION = "agent-guild/allocation-receipts/v1"
# The bound is on trial trees times edges, not on the number of logical tables.
WORK = 250000


def _forest(edges, totals):
    """Bounding box of the non-tree edges of a maximum-weight forest."""
    parent = {v: v for pair in edges for v in pair}

    def find(a):
        while a != parent[a]:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    tree, extra = [], []
    for limit, edge in sorted(((min(totals[a], totals[b]), (a, b))
                               for a, b in edges), reverse=True):
        x, y = map(find, edge)
        if x == y:
            extra.append((edge, limit + 1))
        else:
            parent[x] = y
            tree.append(edge)
    return tree, extra


def _leaves(tree):
    remaining = defaultdict(set)
    for a, b in tree:
        remaining[a].add(b)
        remaining[b].add(a)
    while remaining:
        v = min(v for v in remaining if len(remaining[v]) <= 1)
        adjacent = remaining.pop(v)
        if adjacent:
            w = next(iter(adjacent))
            remaining[w].remove(v)
            yield v, w


def _small(totals, tree, extra, selected, need):
    # One choice of all non-tree entries gives at most one full table.
    order = list(_leaves(tree))
    count = yes = 0
    for values in product(*(range(n) for _, n in extra)):
        free = totals.copy()
        score = 0
        for ((a, b), _), value in zip(extra, values):
            free[a] -= value
            free[b] -= value
            if (a, b) in selected:
                score += value
        if min(free.values()) < 0:
            continue
        for v, w in order:
            x = free[v]
            free[w] -= x
            free[v] = 0
            if free[w] < 0:
                break
            if (v, w) in selected or (w, v) in selected:
                score += x
        else:
            if not any(free.values()):
                count += 1
                yes += score >= need
    _check(count > 0, "count_conflict")
    return count, yes


def _center(edges, totals):
    # Prefer a feasible interior point to get a better lower bound.
    degrees = Counter(v for pair in edges for v in pair)
    start = min(totals[v] // count for v, count in degrees.items())
    for k in dict.fromkeys([start, start // 2, start // 4, 1, 0]):
        if k > start:
            continue
        residual = {v: n - k * degrees[v] for v, n in totals.items()}
        point = T._network(edges, residual)
        if point is not None:
            return {e: x + k for e, x in point.items()}
    raise T.A._Invalid("count_conflict")


def _cycles(edges, totals, selected):
    # Alternate signs around each chosen cycle. They may share vertices but
    # never an edge, so these integer variations can be applied independently.
    seed = _center(edges, totals)
    cycles = []
    active = list(edges)
    while True:
        path = Q._cycle(active)
        if not path:
            break
        cycle = []
        for v, w in zip(path, path[1:] + path[:1]):
            edge = (v, w) if v[0] == "event" else (w, v)
            active.remove(edge)
            cycle.append(edge)
        offset = -min(seed[e] for e in cycle[::2])
        end = min(seed[e] for e in cycle[1::2])
        slope = sum((-1) ** i for i, e in enumerate(cycle) if e in selected)
        _check(abs(slope) <= 1, "count_conflict")
        cycles.append((offset, end, slope))
    return sum(seed[e] for e in selected), cycles


def _large(edges, totals, selected, need, rank, upper):
    score, cycles = _cycles(edges, totals, selected)
    n = prod(b - a + 1 for a, b, _ in cycles)
    _check(0 < n <= upper and len(cycles) <= rank, "count_conflict")
    if rank != len(cycles) and n < upper:
        return n, upper, None, "cycle_bounds"
    # The disjoint cycles either span the cycle space, or their product
    # already meets the forest upper bound. Their box is then exhaustive.
    changes = [(a, b, m) for a, b, m in cycles if a != b and m]
    if not changes:
        yes = n if score >= need else 0
    elif len(changes) == 1:
        a, b, m = changes[0]
        if m < 0:
            a, b = -b, -a
        yes = max(0, b - max(a, need - score) + 1) * (n // (b - a + 1))
    else:
        yes = None
    return n, n, yes, "cycle_product"


def _bounds(totals, floors, facts, target, eligible, threshold, work=WORK):
    remain = totals.copy()
    need = threshold
    free = []
    for (a, b), floor in sorted(floors.items()):
        x = facts.get((a, b), floor)
        remain[a] -= x
        remain[b] -= x
        if a in eligible and b == target:
            need -= x
        if (a, b) not in facts:
            free.append((a, b))
    _check(min(remain.values()) >= 0, "count_conflict")
    # A zero residual fixes every incident unknown at its floor.
    free = [e for e in free if all(remain[v] for v in e)]
    _check(all(not x or any(v in e for e in free) for v, x in remain.items()), "count_conflict")
    lower = upper = 1
    own_count = 1
    own_yes = int(need <= 0)
    methods = []
    for edges in Q._components(free):
        vertices = {v for e in edges for v in e}
        margins = {v: remain[v] for v in sorted(vertices)}
        tree, extra = _forest(edges, margins)
        selected = {(a, b) for a, b in edges if b == target and a in eligible}
        box = prod(n for _, n in extra)
        cost = box * (len(edges) + len(vertices))
        if cost <= work:
            work -= cost
            lo, yes = _small(margins, tree, extra, selected, need)
            hi = lo
            method = "forest_enumeration"
        else:
            lo, hi, yes, method = _large(edges, margins, selected, need, len(extra), box)
        if target in vertices:
            own_count = lo
            own_yes = yes
        methods.append(method)
        lower *= lo
        upper *= hi
    yes = None if own_yes is None or lower != upper else own_yes * (lower // own_count)
    return lower, upper, yes, sorted(methods)


def _decimal(n):
    # A product of many independent finite bounds can exceed the runtime's
    # decimal conversion limit. Never weaken the process-wide limit.
    chunks = []
    while n >= 10 ** 240:
        n, tail = divmod(n, 10 ** 240)
        chunks.append(str(tail).zfill(240))
    return str(n) + "".join(reversed(chunks))


def explain(plan, events, *, target, eligible, threshold, context_sha256, question_sha256,
            offers, fee_cap, index=None, known=None, answers=None, request_sha256=None):
    """Record what the supplied evidence implies. Nothing here validates
    authorship, observes money, authorizes a retry or approves a job.
    """
    report = T.review(plan, events, target=target, eligible=eligible, threshold=threshold,
                      context_sha256=context_sha256, question_sha256=question_sha256,
                      offers=offers, fee_cap=fee_cap, index=index, known=known,
                      answers=answers, request_sha256=request_sha256)
    base = dict(version=VERSION, decision="hold", authorized_actions=[],
                source_verified=False, transfer_verified=False, bookable_units=None)
    if report["reason"] not in ("arithmetic_only", "reports_needed", "insufficient_offers",
                                "above_cap", "search_limit") or "before" not in report:
        return dict(base, reason=report["reason"])
    resolved = report["reason"] == "arithmetic_only"
    if not resolved and (answers is not None or request_sha256 is not None):
        return dict(base, reason="unused_answer")
    try:
        pin, t, k, group, totals, floors, facts, _ = T._inputs(
            plan, events, target, eligible, threshold, context_sha256, index,
            [] if known is None else known)
        _check(pin == question_sha256, "question_mismatch")
        if answers is not None:
            facts.update(T._facts(answers, floors))
        low, high = map(int, report["after" if resolved else "before"])
        condition = "always" if low >= k else "never" if high < k else "undetermined"
        _check(condition == report.get("condition", "undetermined"), "count_conflict")
        lower, upper, yes, methods = _bounds(totals, floors, facts, t, group, k)
        # For the split network the feasible integer projection is an interval.
        # Moving one unit along a residual path fills each intermediate value.
        lower = max(lower, high - low + 1)
        _check(lower <= upper, "count_conflict")
        if resolved and lower == upper:
            forced = lower if condition == "always" else 0
            _check(yes is None or yes == forced, "count_conflict")
            yes = forced
        if yes is not None:
            _check(0 <= yes <= lower == upper and (resolved or 0 < yes < lower), "count_conflict")
        # Decimal strings match the input's integer representation. No ratio
        # implies that the different possible tables have equal probability.
        counts = dict(unit="complete_integer_tables", minimum=_decimal(lower), maximum=_decimal(upper),
                      exact=_decimal(lower) if lower == upper else None,
                      meeting=None if yes is None else _decimal(yes),
                      below=None if yes is None else _decimal(lower - yes), methods=methods)
        return dict(base, reason="conditional_evidence", predicate=condition, review=report,
                    remaining=counts, question_sha256=pin,
                    evidence_stage="with_answer" if answers else "original")
    except T.A._Invalid as exc:
        return dict(base, reason=str(exc))
