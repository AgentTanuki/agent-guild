"""Does one assignment meet its threshold from the designated events?

Conditional integer math only. Authenticate the scope, evidence and quotes
outside this module. No network, payment, journal write or permission.
Python 3.10+, standard library.
"""
from collections import Counter, defaultdict, deque
from hashlib import sha256
import json

if __package__:
    from . import agentguild_allocation_queries as Q
else:
    import agentguild_allocation_queries as Q

A = Q.A
_check = A._check
VERSION = "agent-guild/threshold-queries/v1"
ALL = ("all",)
SOURCE = ("job", -1)
SINK = ("job", -2)
LIMIT = 8192


def _key(k, part):
    _check(type(k) is list and len(k) == 2 and all(type(x) is int for x in k), "invalid_key")
    return (part, *k)


def _units(x):
    _check(type(x) is str and Q._FEE.fullmatch(x), "invalid_units")
    return int(x)


def _facts(rows, floors):
    _check(type(rows) is list and len(rows) <= len(floors), "invalid_amounts")
    data = {}
    for row in rows:
        _check(type(row) is list and len(row) == 5, "invalid_amount")
        e = _key(row[:2], "event")
        j = _key(row[2:4], "job")
        amount = _units(row[4])
        _check((e, j) in floors and amount >= floors[e, j], "unlisted_amount")
        _check((e, j) not in data, "repeated_amount")
        data[e, j] = amount
    return data


def _inputs(plan, events, target, eligible, threshold, context_sha256, index, known):
    scope, jobs, sent, copies = Q._read(plan, events)
    t = _key(target, "job")
    k = _units(threshold)
    _check(type(eligible) is list and len(eligible) <= len(sent), "invalid_subset")
    group = {_key(e, "event") for e in eligible}
    _check(len(eligible) == len(group) and all(e[1:] in sent for e in group), "invalid_subset")
    _check(t[1:] in jobs, "unknown_target")
    if index is None:
        g = {(("event", *e), ("job", *j)): 0 for e in sent for j in jobs if sent[e][0] == jobs[j][0]}
        _check(len(g) <= Q.MAX_LINKS, "graph_size")
        margins = {("job", *j): n for j, (_, n) in jobs.items()}
        margins.update({("event", *e): n for e, (_, n) in sent.items()})
    else:
        margins, graph = Q._graph(index, scope, jobs, sent)
        g = dict.fromkeys(graph, 1)
    facts = _facts(known, g)
    obj = [VERSION, target, sorted(eligible), threshold, sorted(known),
           None if index is None else sha256(index).hexdigest()]
    data = json.dumps(obj, separators=(",", ":")).encode("ascii")
    pin = A._commit(plan, scope, sent, data, context_sha256)
    return pin, t, k, group, margins, g, facts, copies


def question(plan, events, *, target, eligible, threshold, context_sha256, index=None, known=None):
    """Create a local commitment to the inputs, never proof of their origin."""
    return _inputs(plan, events, target, eligible, threshold, context_sha256,
                   index, [] if known is None else known)[0]


def _network(edges, totals, lower=()):
    # Q._flow assumes lower bound 1 everywhere. Shift the margins so we
    # can request an arbitrary set of unit floors on the residual edges.
    d = totals.copy()
    for link in edges:
        if link not in lower:
            for v in link:
                d[v] += 1
    f = Q._flow(edges, d)
    if f is not None:
        return {l: x - (l not in lower) for l, x in f.items()}


def _augment(arcs, start, end, limit):
    """Integral flow up to limit. If it stops earlier, return the source side."""
    cap = defaultdict(dict)
    for (a, b), n in arcs.items():
        cap[a][b] = n
        cap[b].setdefault(a, 0)
    value = 0
    while value < limit:
        prev = {start: None}
        todo = deque(prev)
        while todo and end not in prev:
            v = todo.popleft()
            for u, c in cap[v].items():
                if c and u not in prev:
                    prev[u] = v
                    todo.append(u)
        if end not in prev:
            return value, set(prev)
        r = end
        path = []
        while r != start:
            path.append((prev[r], r))
            r = prev[r]
        step = min([limit - value] + [cap[a][b] for a, b in path])
        for a, b in path:
            cap[a][b] -= step
            cap[b][a] += step
        value += step
    return value, set()


def _bounds(margins, floors, fixed, target, group):
    total = margins.copy()
    base = 0
    edges = []
    for link in sorted(floors):
        e, j = link
        n = fixed.get(link, floors[link])
        total[e] -= n
        total[j] -= n
        if j == target and e in group:
            base += n
        if link not in fixed:
            edges.append(link)
    flow = _network(edges, total)
    _check(flow is not None, "inconsistent_totals")
    # Split off the target. A unit path from SOURCE to SINK moves one
    # target unit from the complement to the designated events.
    split = {}
    caps = {}
    high = 0
    for (e, j), n in flow.items():
        v = j
        if j == target:
            v = SINK if e in group else SOURCE
            if e in group:
                high += n
        split[e, v] = (e, j)
        caps[e, v] = total[target]
        caps[v, e] = n
    left = total.pop(target)
    low = high - _augment(caps, SINK, SOURCE, high)[0]
    top = high + _augment(caps, SOURCE, SINK, left - high)[0]
    return low + base, top + base, base, left, split, total


def _cell(e, j):
    return ("entry", *e[1:], *j[1:])


def _reports(offers, graph):
    contents = defaultdict(set)
    for e, j in graph:
        for key in (e, j, _cell(e, j), ALL):
            contents[key].add((e, j))
    _check(type(offers) is list and len(offers) <= len(contents), "invalid_offers")
    prices = {}
    for quote in offers:
        _check(type(quote) is list and len(quote) in (2, 4, 6) and type(quote[0]) is str and
               all(type(i) is int for i in quote[1:-1]), "invalid_offer")
        key = tuple(quote[:-1])
        _check(key in contents and key not in prices, "invalid_offer")
        prices[key] = Q._price(quote[-1])
    # Strict total order by price, number, count of quoted cells and sorted keys.
    n = len(prices)
    lines = 1 + sum(len(contents[key]) for key in prices)
    lex = (n + 1) << n
    weights = {}
    for i, key in enumerate(sorted(prices)):
        value = (prices[key] * (n + 1) + 1) * lines + len(contents[key])
        weights[key] = value * lex + (1 << n) - (1 << (n - 1 - i))
    return prices, weights, contents


def _arcs(graph, total, downward, omit=()):
    for (e, v), link in graph.items():
        if link in omit or not total[e]:
            continue
        if v != SOURCE and (total[v] or v == SINK):
            yield e, v, link
        if v != SINK and total[v] and (downward is None or downward[e, v]):
            yield v, e, link


def _cut(graph, total, downward, target, weights):
    # Pay either for the exact cell (one edge) or a report (one vertex).
    # Split vertices keep both directions of any single report together.
    root = ("begin",)
    mid = ("middle",)
    cost = 1 + sum(weights.values())
    labels = {(root, mid): ALL, (mid, SOURCE): target}
    for v in total:
        if v not in (SOURCE, SINK):
            labels[(v, 0), (v, 1)] = v
    for u, v, link in _arcs(graph, total, downward):
        a = u if u == SOURCE else (u, 1)
        b = v if v == SINK else (v, 0)
        labels[a, b] = _cell(*link)
    cap = {edge: weights.get(key, cost) for edge, key in labels.items()}
    value, seen = _augment(cap, root, SINK, cost)
    if value == cost:
        return None
    cut = {k for (u, v), k in labels.items() if u in seen and v not in seen}
    _check(sum(weights[k] for k in cut) == value, "cut_error")
    return value, tuple(sorted(cut))


def _choose(graph, total, target, weights, contents):
    # A crossing can always be taken from k-1 to k. A feasible point with
    # spare amount on all decreasing edges makes every path achievable.
    extra = {l for l in graph if l[1] != SINK and total[l[0]] and total[l[1]]}
    interior = _network(graph, total, extra)
    upper = _cut(graph, total, None, target, weights)
    if interior is not None:
        _check(upper is not None, "insufficient_offers")
        return upper[1]
    seed = _network(graph, total)
    _check(seed is not None, "threshold_error")
    lower = _cut(graph, total, seed, target, weights)
    _check(lower is not None, "insufficient_offers")
    if lower == upper:
        return upper[1]

    # A path is real only if its downward edges can carry one extra
    # unit at the same time. Keep all edges in this feasibility test.
    tests = {}
    steps = 0

    def witness(omit):
        nonlocal steps
        adj = defaultdict(list)
        for u, v, l in _arcs(graph, total, None, omit):
            adj[u].append((v, l))
        rev = defaultdict(list)
        for x in adj:
            for y, _ in adj[x]:
                rev[y].append(x)
        live = {SINK}
        todo = [SINK]
        while todo:
            for v in rev[todo.pop()]:
                if v not in live:
                    live.add(v)
                    todo.append(v)

        def visit(u, vertices, path):
            nonlocal steps
            steps += 1
            _check(steps <= LIMIT, "search_limit")
            if u == SINK:
                key = frozenset(vertices)
                if key not in tests:
                    _check(len(tests) < Q.MAX_WITNESSES, "search_limit")
                    down = {(edge[0], v) for v, edge in zip(vertices[::2], path[::2])}
                    tests[key] = _network(graph, total, down) is not None
                return path if tests[key] else None
            for v, l in adj[u]:
                if v in live and v not in vertices:
                    found = visit(v, vertices + [v], path + [l])
                    if found:
                        return found
        if SOURCE in live:
            return visit(SOURCE, [SOURCE], [])

    omit = set().union(*(contents[key] for key in lower[1]))
    if not witness(omit):
        return lower[1]
    best = upper
    seen = {}

    def visit(chosen, value, reported):
        nonlocal best
        if best and value >= best[0] or value >= seen.get(reported, value + 1):
            return
        _check(len(seen) < LIMIT, "search_limit")
        seen[reported] = value
        path = witness(reported)
        if not path:
            best = value, tuple(sorted(chosen))
            return
        options = {k for e, j in path for k in (ALL, e, j, _cell(e, j)) if k in weights}
        for k in sorted(options, key=weights.get):
            visit(chosen + (k,), value + weights[k], reported | contents[k])

    visit((), 0, frozenset())
    _check(best is not None, "insufficient_offers")
    return best[1]


def review(plan, events, *, target, eligible, threshold, context_sha256,
           question_sha256, offers, fee_cap, index=None, known=None, answers=None, request_sha256=None):
    """Classify an arithmetic condition or price a sufficient fixed set.

    A missing index permits any nonnegative split within each recipient.
    If provided, the index must list every positive pair and only those
    pairs. Trust and rights to all inputs must be established separately.
    """
    out = dict(version=VERSION, decision="hold", authorized_actions=[],
               transfer_verified=False, source_verified=False, bookable_units=None)
    try:
        cap = Q._price(fee_cap)
        pin, t, k, group, margins, floors, fixed, copies = _inputs(
            plan, events, target, eligible, threshold, context_sha256,
            index, [] if known is None else known)
        _check(A._pin(question_sha256) and pin == question_sha256, "question_mismatch")
        prices, weights, contents = _reports(offers, floors)
        low, high, base, left, graph, total = _bounds(margins, floors, fixed, t, group)
        info = dict(question_sha256=pin, before=[str(low), str(high)], repeated_events=copies)
        selected = ()
        if low < k <= high:
            total[SINK] = k - 1 - base
            total[SOURCE] = left - total[SINK]
            try:
                selected = _choose(graph, total, t, weights, contents)
            except A._Invalid as exc:
                return dict(out, reason=str(exc), **info)
        fee = sum(prices[q] for q in selected)
        info.update(minimum_fee_units=str(fee))
        if fee > cap:
            return dict(out, reason="above_cap", **info)
        need = set().union(*(contents[q] for q in selected))
        info.update(selection=[[*q, str(prices[q])] for q in selected],
                    required_cells=len(need), quoted_cells=sum(len(contents[q]) for q in selected))
        if need:
            message = [VERSION, pin, fee_cap, sorted(offers), info["selection"]]
            digest = sha256(json.dumps(message, separators=(",", ":")).encode("ascii")).hexdigest()
            info.update(request_sha256=digest)
            if request_sha256 is not None or answers is not None:
                _check(A._pin(request_sha256) and digest == request_sha256, "request_mismatch")
        else:
            _check(request_sha256 is None, "request_mismatch")
        if answers is None and need:
            return dict(out, reason="reports_needed", **info)
        if answers is not None:
            rows = _facts(answers, floors)
            _check(set(rows) == need, "answer_coverage")
            _check(all(v == fixed.get(l, v) for l, v in rows.items()), "answer_conflict")
            low, high = _bounds(margins, floors, {**fixed, **rows}, t, group)[:2]
        _check(low >= k or high < k, "threshold_error")
        return dict(out, reason="arithmetic_only", condition="always" if low >= k else "never",
                    after=[str(low), str(high)], **info)
    except A._Invalid as exc:
        return dict(out, reason=str(exc))
