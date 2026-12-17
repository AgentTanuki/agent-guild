"""Recover an indexed payout table locally, with bounded exact report selection.

All claims are conditional on authenticated scope, margin totals and the original
positive incidence list. Do not fetch another party's data without permission.
There is no payment, communications or bookkeeping interface. Python 3.10+.
"""
from collections import Counter, defaultdict, deque
from fractions import Fraction
from hashlib import sha256
import re

if __package__:
    from . import agentguild_allocations as A
else:
    import agentguild_allocations as A

VERSION = "agent-guild/allocation-queries/v1"
INDEX = A.SPLITS.removesuffix(b",units")
ALL = ("all", 0, 0)
MAX_NODES = 80
MAX_LINKS = 192
MAX_VISITS = 16000
MAX_WITNESSES = 512
MAX_PATHS = 24000
_FEE = re.compile(r"0|[1-9][0-9]{0,29}")
_check = A._check


def _encode(scope, links, amounts=None):
    rows = [A.SPLITS if amounts is not None else INDEX]
    for e, j in sorted(links):
        line = f"{scope},{e[1]},{e[2]},{j[1]},{j[2]}"
        if amounts is not None:
            line += f",{amounts[e, j]}"
        rows.append(line.encode("ascii"))
    return b"\n".join(rows) + b"\n"


def _pin(plan, scope, sent, index, context, digest):
    _check(A._pin(digest), "record_pin_required")
    material = VERSION.encode("ascii") + b"\0" + bytes.fromhex(digest) + index
    return A._commit(plan, scope, sent, material, context)


def _read(plan, events):
    scope, jobs, sent, copies, conflicts = A._read(plan, events)
    _check(not conflicts, "conflicting_event")
    _check(0 < len(sent) and len(sent) + len(jobs) <= MAX_NODES, "graph_size")
    return scope, jobs, sent, copies


def _links(amounts):
    return {(("event", *e), ("job", *j)): n for (e, j), n in amounts.items()}


def seal(plan, events, allocation, context_sha256):
    """At original issuance only. Protect both commitments outside this module."""
    scope, jobs, sent, _ = _read(plan, events)
    amounts = A._matrix(allocation, scope)
    _check(len(amounts) <= MAX_LINKS, "graph_size")
    _check(not any(A._conservation(jobs, sent, amounts)), "inconsistent_totals")
    typed = _links(amounts)
    _check(allocation == _encode(scope, typed, typed), "noncanonical_record")
    index = _encode(scope, typed)
    digest = A.source_digest(plan, events, allocation, context_sha256)
    return dict(index=index, protected_record_sha256=digest,
                protected_index_sha256=_pin(plan, scope, sent, index, context_sha256, digest))


def _graph(index, scope, jobs, sent):
    _check(type(index) is bytes and len(index) <= A.SIZE and
           index.startswith(INDEX + b"\n") and index.endswith(b"\n"), "invalid_index")
    raw = index[len(INDEX) + 1:-1].split(b"\n", MAX_LINKS)
    _check(len(raw) <= MAX_LINKS, "graph_size")
    ones = A.SPLITS + b"\n" + b"".join(row + b",1\n" for row in raw)
    amounts = A._matrix(ones, scope)
    A._conservation(jobs, sent, amounts)  # checks labels and recipients
    links = tuple(sorted(_links(amounts)))
    _check(index == _encode(scope, links), "noncanonical_index")
    margins = {("job", *j): n for j, (_, n) in jobs.items()}
    margins.update({("event", *e): n for e, (_, n) in sent.items()})
    _check(set(margins) == {v for edge in links for v in edge}, "incomplete_index")
    return margins, links


def _price(value):
    _check(type(value) is str and _FEE.fullmatch(value), "invalid_fee")
    return int(value)


def _fees(offers, margins):
    _check(type(offers) is list and len(offers) <= len(margins) + 1, "invalid_offers")
    quotes = {}
    for row in offers:
        _check(type(row) is list and len(row) == 4, "invalid_offer")
        kind, a, b, fee = row
        _check(type(kind) is str and type(a) is type(b) is int and
               0 <= a < 10**9 and 0 <= b < 10**9, "invalid_offer")
        key = (kind, a, b)
        _check(key == ALL or key in margins, "unknown_offer")
        _check(key not in quotes, "repeated_offer")
        quotes[key] = _price(fee)
    return quotes


def _trim(g):
    # Vertices of degree at most one cannot participate in a cycle.
    while g:
        d = Counter(v for edge in g for v in edge)
        if min(d.values()) >= 2:
            break
        g = tuple((e, j) for e, j in g if d[e] >= 2 and d[j] >= 2)
    return g


def _components(g):
    adj = defaultdict(set)
    for u, v in g:
        adj[u].add(v)
        adj[v].add(u)
    todo = set(adj)
    while todo:
        seen = {min(todo)}
        stack = list(seen)
        while stack:
            for v in adj[stack.pop()] - seen:
                stack.append(v)
                seen.add(v)
        todo.difference_update(seen)
        yield tuple(edge for edge in g if edge[0] in seen)


def _flow(g, margins, interior=()):
    # Subtract mandatory positive amounts. Test residual integer flow with
    # augmenting paths. A second unit in the core certifies +/-1 cycle moves.
    rem = margins.copy()
    cap = defaultdict(dict)
    src, dst = "source", "sink"

    def arc(u, v, amount):
        cap[u][v] = amount
        cap[v][u] = 0

    for e, j in g:
        lower = 2 if (e, j) in interior else 1
        rem[e] -= lower
        rem[j] -= lower
        arc(e, j, margins[e])
    if min(rem.values()) < 0:
        return None
    for v, n in rem.items():
        if v[0] == "event":
            arc(src, v, n)
        else:
            arc(v, dst, n)
    need = sum(cap[src].values())
    if need != sum(cap[v][dst] for v in cap[dst]):
        return None
    while need:
        prev = {src: None}
        q = deque([src])
        while q and dst not in prev:
            u = q.popleft()
            for v, c in cap[u].items():
                if c and v not in prev:
                    prev[v] = u
                    q.append(v)
        if dst not in prev:
            return None
        path = []
        v = dst
        while v != src:
            path.append((prev[v], v))
            v = prev[v]
        step = min(cap[u][v] for u, v in path)
        for u, v in path:
            cap[u][v] -= step
            cap[v][u] += step
        need -= step
    return {(e, j): cap[j][e] + 1 + ((e, j) in interior) for e, j in g}


def _cycle(g):
    adj = defaultdict(list)
    for u, v in g:
        adj[u].append(v)
        adj[v].append(u)
    seen = set()
    path = []
    active = {}

    def walk(u, parent):
        seen.add(u)
        active[u] = len(path)
        path.append(u)
        for v in adj[u]:
            if v == parent:
                continue
            if v in active:
                return path[active[v]:]
            if v not in seen:
                found = walk(v, u)
                if found:
                    return found
        active.pop(u)
        path.pop()

    for u in adj:
        if u not in seen:
            result = walk(u, None)
            if result:
                return result
    return []


def _obstructions(g, margins):
    # A spare unit at every edge of the core lets us perturb any cycle.
    # On the boundary, test possible cycles against the actual margins.
    core = set(_trim(g))
    if _flow(g, margins, core) is not None:
        return None
    _check(_flow(g, margins) is not None, "inconsistent_totals")
    counts = Counter(v for edge in g for v in edge)
    eligible = {v for v in margins if margins[v] > counts[v]}
    cache = {}
    steps = 0

    def can_move(path):
        # After removing one unit at each vertex of a cycle, any feasible
        # table can be extended in two distinct ways by alternating edges.
        key = frozenset(path)
        if key not in cache:
            _check(len(cache) < MAX_WITNESSES, "search_limit")
            reduced = {v: n - (v in key) for v, n in margins.items()}
            cache[key] = _flow(g, reduced) is not None
        return cache[key]

    def find(edges):
        adj = defaultdict(list)
        for e, j in edges:
            if e in eligible and j in eligible:
                adj[e].append(j)
                adj[j].append(e)

        def visit(path):
            nonlocal steps
            steps += 1
            _check(steps <= MAX_PATHS, "search_limit")
            for v in adj[path[-1]]:
                if v == path[0] and len(path) >= 4 and path[1] < path[-1]:
                    if can_move(path):
                        return path
                elif v > path[0] and v not in path:
                    found = visit(path + [v])
                    if found:
                        return found

        for start in adj:
            found = visit([start])
            if found:
                return found
        return []
    return find


def _smallest(g, fees, witness=None):
    find = witness or _cycle
    degrees = Counter(v for edge in g for v in edge)
    work = 0

    def score(t):
        return sum(fees[x] for x in t), len(t), sum(degrees[x] for x in t), tuple(sorted(t))

    def solve(group):
        seen = {}
        best = None

        def visit(edges, selected):
            nonlocal best, work
            work += 1
            _check(work <= MAX_VISITS, "search_limit")
            rank = score(selected)
            if best is not None and rank >= best:
                return
            h = _trim(edges)
            if not h:
                best = rank
                return
            if h in seen and seen[h] <= rank:
                return
            seen[h] = rank
            obstruction = find(h)
            if not obstruction:
                best = rank
                return
            d = Counter(x for edge in h for x in edge)
            # Removing v cuts cycle rank by at most degree(v) - 1.
            # E - V + 1 is a lower bound even after a disconnection.
            need = 1 if witness else len(h) - len(d) + 1
            benefit = {v: n - 1 for v, n in d.items() if v in fees}
            if sum(benefit.values()) < need:
                return
            rate = {v: Fraction(fees[v], n) for v, n in benefit.items()}
            if best is not None:
                floor = rank[0]
                for v in sorted(benefit, key=rate.get):
                    take = min(need, benefit[v])
                    floor += fees[v] * take // benefit[v]
                    need -= take
                    if not need:
                        break
                if floor > best[0]:
                    return
            # At least one endpoint on this cycle must be reported.
            candidates = [v for v in obstruction if v in fees]
            for v in sorted(candidates, key=lambda x: (rate[x], -d[x], x)):
                visit(tuple(e for e in h if v not in e), selected + (v,))

        visit(group, ())
        return best

    whole = (fees[ALL], 1, len(g), (ALL,)) if ALL in fees else None
    core = _trim(g)
    if not core or (witness and not find(core)):
        return score(())
    if whole and whole[0] == 0:
        # Only a free single report can tie on both price and number.
        singles = [score((v,)) for v in degrees if fees.get(v) == 0
                   and not find(tuple(e for e in core if v not in e))]
        return min([whole] + singles)
    selected = ()
    for group in _components(core):
        part = solve(group)
        if part is None:
            _check(whole is not None, "insufficient_offers")
            return whole
        selected += part[3]
    best = score(selected)
    return min(whole, best) if whole else best


def _complete(g, margins, known):
    left = margins.copy()
    for (e, j), n in known.items():
        left[e] -= n
        left[j] -= n
    missing = tuple(edge for edge in g if edge not in known)
    inferred = _flow(missing, left)
    _check(inferred is not None, "inconsistent_answers")
    return {**known, **inferred}


def recover(plan, events, index, *, context_sha256, protected_record_sha256,
            protected_index_sha256, offers, fee_cap, answers=None, return_table=False):
    """Select reports or check their combined answer. Always hold.

    Offers use [kind, alias, position_or_role, price_string] in one agreed
    integer fee unit. Use 'all', 0, 0 for a complete file. Keep the same
    authenticated offers through both calls. No side effects or retrieval.
    """
    base = dict(version=VERSION, decision="hold", authorized_actions=[],
                provenance_verified=False, transfer_verified=False, bookable_units=None)
    try:
        _check(type(return_table) is bool, "invalid_option")
        cap = _price(fee_cap)
        scope, jobs, sent, copies = _read(plan, events)
        _check(type(index) is bytes and len(index) <= A.SIZE, "invalid_index")
        expected = _pin(plan, scope, sent, index, context_sha256, protected_record_sha256)
        _check(A._pin(protected_index_sha256) and expected == protected_index_sha256,
               "index_mismatch")
        margins, links = _graph(index, scope, jobs, sent)
        prices = _fees(offers, margins)
        witness = _obstructions(links, margins)
        fee, count, payload, selected = _smallest(links, prices, witness)
        if fee > cap:
            return dict(base, reason="above_cap", minimum_fee_units=str(fee))
        targets = {edge for edge in links if ALL in selected or any(v in selected for v in edge)}
        detail = dict(minimum_fee_units=str(fee), reports=count,
                      selection=[[*v, str(prices[v])] for v in selected],
                      quoted_rows=payload, distinct_answers=len(targets),
                      inferred_rows=len(links) - len(targets), repeated_events=copies)
        if answers is None and targets:
            return dict(base, reason="reports_needed", **detail)
        known = {} if answers is None else _links(A._matrix(answers, scope))
        _check(set(known) == targets, "answer_coverage")
        if answers is not None:
            _check(answers == _encode(scope, known, known), "noncanonical_answers")
        full = _complete(links, margins, known)
        raw = _encode(scope, links, full)
        result = A.compare(plan, events, sha256(plan).hexdigest(), allocation=raw,
                           context_sha256=context_sha256,
                           protected_record_sha256=protected_record_sha256)
        _check(result["reason"] == "supplied_allocation_balances", "record_mismatch")
        if return_table:
            detail["allocation"] = raw.decode("ascii")
        return dict(base, reason="matches_record", **detail)
    except A._Invalid as exc:
        return dict(base, reason=str(exc))
