import json
import unittest
from unittest.mock import patch
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from example import T, PLAN, EVENTS, ASK, QUOTES

from collections import Counter, defaultdict
import itertools as it
from agentguild_threshold_queries import (_reports, _bounds, _choose, _cell, ALL, _cut,
              SOURCE, SINK, _network, _arcs)
def _group(g, n):
    batches = defaultdict(list)
    for order in it.combinations_with_replacement(range(len(g)), n):
        d = Counter(order)
        y = tuple(d[i] for i in range(len(g)))
        totals = Counter()
        for edge, k in zip(g, y):
            for node in edge:
                totals[node] += k
        key = tuple(totals[q] for q in sorted(totals))
        batches[key].append(y)
    return list(batches.items())

def _brute(g, prices, outcomes, truth, widths=None):
    keys = tuple(sorted(prices))
    scope = {q: {i for i, (e, j) in enumerate(g) if q in (e, j, _cell(e, j), ALL)} for q in keys}
    if not widths:
        widths = {q: len(scope[q]) for q in scope}
    conflicts = {sum(1 << i for i, (a, b) in enumerate(zip(ta, tb)) if a != b)
                 for ta, t1 in zip(outcomes, truth) if t1
                 for tb, t2 in zip(outcomes, truth) if not t2}
    hits = {q: sum(1 << i for i in z) for q, z in scope.items()}
    def rank(pick):
        return sum(prices[q] for q in pick), len(pick), sum(widths[q] for q in pick), pick
    order = sorted((rank(q) for n in range(len(keys) + 1) for q in it.combinations(keys, n)))
    for r in order:
        bits = 0
        for q in r[3]:
            bits |= hits[q]
        if all(c & bits for c in conflicts):
            return r[3]

def _one(g, totals, data, t, group, threshold, offers, tracker):
    fixed = {}
    floors = dict.fromkeys(g, 0)
    measure = [sum(y[i] for i, (e, j) in enumerate(g) if j == t and e in group)
               for y in data]
    truth = [v >= threshold for v in measure]
    low, high, base, left, graph, total = _bounds(totals, floors, fixed, t, group)
    if (low, high) != (min(measure), max(measure)):
        raise RuntimeError((low, high, measure))
    prices, weights, content = _reports(offers, floors)
    tracker["cases"] += 1
    tracker["possible_tables"] += len(data)
    if low >= threshold or high < threshold:
        tracker["local"] += 1
        return
    total[SINK] = threshold - 1 - base
    total[SOURCE] = left - total[SINK]
    expect = _brute(g, prices, data, truth)
    if expect is None:
        tracker["unavailable"] += 1
    else:
        tracker["selection"] += 1
    try:
        actual = _choose(graph, total, t, weights, content)
    except ValueError as exc:
        if str(exc) != "insufficient_offers":
            raise
        actual = None
    if actual != expect:
        raise RuntimeError((actual, expect, g, totals, t, group, threshold, offers, data))
    upper = _cut(graph, total, None, t, weights)
    source = _network(graph,total)
    lower = _cut(graph,total,source,t,weights)
    if upper != lower:
        tracker["different"] += 1
    if expect != (upper and upper[1]):
        tracker["need_bounds"] += 1
    if expect != (lower and lower[1]):
        tracker["need_more"] += 1


PIN = T.question(PLAN, EVENTS, **ASK)
SINGLE = ["entry", 13, 1, 8, 1, "1"]


def check(offers=QUOTES, cap="99", **kw):
    inputs = {**ASK, **kw}
    commit = {k: v for k, v in inputs.items() if k not in ("answers", "request_sha256")}
    return T.review(PLAN, EVENTS, **inputs, offers=offers, fee_cap=cap,
                    question_sha256=T.question(PLAN, EVENTS, **commit))


def response(rows, offers=QUOTES, cap="99", **kw):
    original = check(offers=offers, cap=cap, **kw)
    return check(offers=offers, cap=cap, **kw, answers=rows, request_sha256=original["request_sha256"])


class Threshold(unittest.TestCase):
    def test_local(self):
        self.assertEqual(check([])["reason"], "insufficient_offers")
        self.assertEqual(check([])["before"], ["4", "8"])
        for q, value in ((0, "always"), (4, "always"), (9, "never")):
            self.assertEqual(check([], threshold=str(q))["condition"], value)
        self.assertEqual(check([], eligible=[])["condition"], "never")
        self.assertEqual(check([], eligible=[[11, 0], [12, 0], [13, 1]])["condition"], "always")

    def test_price(self):
        self.assertEqual(check()["selection"], [SINGLE])
        self.assertEqual(check(offers=QUOTES[:3])["selection"], QUOTES[1:3])
        self.assertEqual(check(offers=QUOTES + [["entry", 13, 1, 7, 1, "0"]])["minimum_fee_units"], "0")
        self.assertEqual(check([["all", "0"], SINGLE])["selection"], [["all", "0"]])
        self.assertNotIn("selection", check(cap="0"))
        self.assertEqual(check(cap="0")["minimum_fee_units"], "1")
        self.assertEqual(check(cap="0")["reason"], "above_cap")

    def test_responses(self):
        for n in range(5):
            r = response([[13, 1, 8, 1, str(n)]])
            self.assertEqual(r["after"], [str(4+n)] * 2)
            self.assertEqual(r["condition"], "always" if n >= 2 else "never")
            self.assertEqual(r["decision"], "hold")
            self.assertFalse(r["source_verified"] or r["transfer_verified"] or r["authorized_actions"])
            self.assertIsNone(r["bookable_units"])

    def test_ties(self):
        offers = [["entry", 13, 1, 7, 1, "1"], ["event", 13, 1, "1"], SINGLE, ["all", "1"]]
        self.assertEqual(check(offers)["selection"], offers[:1])
        self.assertEqual(check(offers), check(list(reversed(offers))))
        self.assertEqual(check(QUOTES[1:3] + [["job", 7, 1, "2"]])["selection"], [["job", 7, 1, "2"]])

    def test_local_knowledge(self):
        self.assertEqual(check([], known=[[13, 1, 7, 1, "2"]])["condition"], "always")
        self.assertEqual(check([], known=[[13, 1, 7, 1, "0"]])["after"], ["8", "8"])
        self.assertEqual(check([], known=[[13, 1, 7, 1, "5"]])["reason"], "inconsistent_totals")
        a = response([[11, 0, 7, 1, "3"], [12, 0, 7, 1, "3"], [13, 1, 7, 1, "2"]],
                     [QUOTES[0]], known=[[11, 0, 7, 1, "2"]])
        self.assertEqual(a["reason"], "answer_conflict")

    def test_coverage(self):
        self.assertEqual(response([])["reason"], "answer_coverage")
        self.assertEqual(response([[11, 0, 7, 1, "2"]])["reason"], "answer_coverage")
        self.assertEqual(response([[13, 1, 8, 1, "1"]] * 2)["reason"], "repeated_amount")
        self.assertEqual(response([[13, 1, 8, 1, "5"]])["reason"], "inconsistent_totals")
        self.assertEqual(response([[13, 1, 7, 1, "1"], [13, 1, 8, 1, "2"]], [QUOTES[4]])["reason"],
                         "inconsistent_totals")
        self.assertEqual(response([[13, 1, 7, 1, "1"], [13, 1, 8, 1, "3"]], [QUOTES[4]])["after"],
                         ["7", "7"])

    def test_request_binding(self):
        request = check()["request_sha256"]
        for opts in [dict(cap="2"), dict(offers=[SINGLE]), dict(threshold="5"),
                     dict(context_sha256="a"*64), dict(request_sha256="b"*64)]:
            kw = {"request_sha256": request, **opts}
            self.assertEqual(check(answers=[[13, 1, 8, 1, "1"]], **kw)["reason"], "request_mismatch")
        self.assertEqual(check(answers=[[13, 1, 8, 1, "0"]])["reason"], "request_mismatch")

    def test_pins(self):
        for k, v in [("target", [8, 1]), ("eligible", [[11, 0]]), ("threshold", "1"),
                     ("context_sha256", "b"*64), ("known", [[11, 0, 7, 1, "1"]])]:
            kw = {**ASK, k: v}
            r = T.review(PLAN, EVENTS, **kw, offers=[], fee_cap="0", question_sha256=PIN)
            self.assertEqual(r["reason"], "question_mismatch")
        self.assertEqual(PIN, T.question(PLAN, EVENTS, **{**ASK, "eligible": [[12, 0], [11, 0]]}))
        r = T.review(PLAN, EVENTS + b"1,11,0,3,5\n", **ASK, offers=[], fee_cap="0", question_sha256=PIN)
        self.assertEqual(r["repeated_events"], 1)
        for extra, reason in [(b"1,11,0,3,4\n", "conflicting_event"), (b"1,11,1,3,5\n", "question_mismatch"),
                              (b"2,11,1,3,5\n", "crossed_scopes")]:
            r = T.review(PLAN, EVENTS + extra, **ASK, offers=[], fee_cap="0", question_sha256=PIN)
            self.assertEqual(r["reason"], reason)

    def test_input_errors(self):
        for q in [True, "01", "+1", "1e2", -1, 0.0, "1\n", "0"*31, "1"*31, [], None]:
            self.assertEqual(check(cap=q)["reason"], "invalid_fee")
            self.assertEqual(response([[13, 1, 8, 1, q]])["reason"], "invalid_units")
        for offers in [QUOTES*2, [{}], [["job", 7, True, "1"]], [["all", 1, 1, "1"]],
                       [["entry", 11, 0, 7, 2, "1"]], [["all", "0.00"]]]:
            self.assertNotIn("selection", check(offers))
        for opts in [dict(target=[8, True]), dict(eligible=[[11, 0], [11, 0]]),
                     dict(eligible=[[13, 0]]), dict(known=[[11, 0, 8, True, "0"]])]:
            r = T.review(PLAN, EVENTS, **{**ASK, **opts}, offers=[], fee_cap="1", question_sha256=PIN)
            self.assertNotIn("condition", r)

    def test_positive_index(self):
        index = T.Q.INDEX + b"\n1,11,0,7,1\n1,12,0,7,1\n1,12,0,8,1\n1,13,1,8,1\n"
        r = check([], index=index)
        self.assertEqual(r["before"], ["8", "8"])
        self.assertEqual(r["condition"], "always")
        with self.assertRaises(ValueError):
            check([], index=index, known=[[11, 0, 7, 1, "0"]])
        with self.assertRaises(ValueError):
            check([], index=index, known=[[13, 1, 7, 1, "2"]])
        with self.assertRaises(ValueError):
            check([], index=index[:-1])

    def test_separate_recipients(self):
        plan = PLAN.replace(b"1,8,1,3,6", b"1,8,1,4,6")
        pin = T.question(plan, EVENTS, **ASK)
        r = T.review(plan, EVENTS, **ASK, offers=[], fee_cap="0", question_sha256=pin)
        self.assertEqual(r["reason"], "inconsistent_totals")

    def test_large_values(self):
        scale = 10**29
        def rescale(table):
            head, *rows = table.rstrip(b"\n").split(b"\n")
            return head + b"\n" + b"".join(line + b"0"*29 + b"\n" for line in rows)
        p, events = rescale(PLAN), rescale(EVENTS)
        kwargs = dict(ASK, threshold=str(6*scale))
        pin = T.question(p, events, **kwargs)
        r = T.review(p, events, **kwargs, offers=[["all", str(9*scale)]],
                     fee_cap=str(9*scale), question_sha256=pin)
        self.assertEqual(r["before"], [str(4*scale), str(8*scale)])
        self.assertEqual(r["minimum_fee_units"], str(9*scale))


class Exactness(unittest.TestCase):
    def test_tight_totals(self):
        events = [("event", i + 1, 0) for i in range(4)]
        a, b, c = [("job", j + 1, 1) for j in range(3)]
        edges = tuple((e, j) for e, side in zip(events, ((a, b, c), (a, b), (a, b), (b, c))) for j in side)
        amounts = {q: 1 for q in events + [a, b]}
        amounts[c] = 2
        lows, highs, _, left, g, d = _bounds(amounts, dict.fromkeys(edges, 0), {}, b, {events[2]})
        self.assertEqual((lows, highs), (0, 1))
        d.update({SINK: 0, SOURCE: left})
        _, weights, contents = _reports([["event", 2, 0, "1"]], edges)
        self.assertIsNone(_cut(g, d, None, b, weights))
        self.assertEqual(_choose(g, d, b, weights, contents), (events[1],))
        with patch.object(T, "LIMIT", 0):
            with self.assertRaisesRegex(ValueError, "search_limit"):
                _choose(g, d, b, weights, contents)

    def test_enumeration(self):
        e = [("event", i, 0) for i in range(1, 4)]
        a, b = ("job", 1, 1), ("job", 2, 1)
        graph = tuple(it.product(e, (a, b)))
        price_sets = [
            [[*_cell(*edge), "1"] for edge in graph],
            [["job", 1, 1, "3"], ["all", "6"]] + [[*k, str(i)] for i, k in enumerate(e)],
            [[*_cell(e[0], b), "0"], [*_cell(e[2], a), "0"]],
            [[*e[1], "0"]]
        ]
        counts = Counter()
        for n in range(2, 7):
            for margins, data in _group(graph, n):
                if len(data) == 1:
                    continue
                totals = dict(zip(sorted(e + [a, b]), margins))
                for threshold in range(1, totals[a] + 1):
                    for group in ({e[0]}, {e[1], e[2]}):
                        for offers in price_sets:
                            _one(graph, totals, data, a, group, threshold, offers, counts)
        self.assertGreater(counts["selection"], 200)
        self.assertGreater(counts["unavailable"], 100)
        print(json.dumps(dict(counts), sort_keys=True))



class JsonTransport(unittest.TestCase):
    def test_question_and_answers(self):
        import check as cli
        raw = Path(__file__).with_name("example.json").read_bytes()
        d = json.loads(raw)
        self.assertEqual(cli.run(raw), check(cap="1"))
        first = {key: value for key, value in d.items() if key in cli.BASE}
        q = cli.run(json.dumps(dict(first, mode="question")).encode("ascii"))
        self.assertEqual(q["reason"], "question_only")
        self.assertEqual(q["question_sha256"], PIN)
        d["request_sha256"] = cli.run(raw)["request_sha256"]
        d["answers"] = [[13, 1, 8, 1, "3"]]
        self.assertEqual(cli.run(json.dumps(d).encode("ascii"))["after"], ["7", "7"])

    def test_bad_inputs(self):
        import check as cli
        raw = Path(__file__).with_name("example.json").read_bytes()
        for v in [b"", b"null", b'"\xff"', b"[]", raw + b"{}", b" " * cli.MAX + raw,
                  b'{"mode":"question",' + raw[1:], b'{"url":"test",' + raw[1:],
                  b'{"known":null,' + raw[1:], raw.replace(b"receipt", b"\\ud800"),
                  raw.replace(b"7,\n", b"7.0,\n"), raw.replace(b"7,\n", b"NaN,\n"),
                  raw.replace(b"7,\n", b"1000000000,\n"), raw.replace(b"7,\n", b"-0,\n"),
                  b"["*5000 + b"]"*5000]:
            result = cli.run(v)
            self.assertEqual(result["decision"], "hold")
            self.assertEqual(result["reason"], "invalid_request")
            self.assertEqual(result["authorized_actions"], [])

if __name__ == "__main__":
    unittest.main()
