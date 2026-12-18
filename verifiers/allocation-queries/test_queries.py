"""Local tests, including an independent exhaustive selection oracle."""
from itertools import combinations, product
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from example import Q, PLAN, EVENTS, SPLITS, ANSWER, OFFERS, CONTEXT, example

A = Q.A


def reorder(rows):
    head, *data = rows.splitlines(keepends=True)
    return head + b"".join(reversed(data))


def brute(graph, quotes):
    # A candidate is sufficient iff union-find inserts all its remaining
    # edges without a cycle. No graph routines from the selection code.
    best = None
    for n in range(len(quotes) + 1):
        for group in combinations(sorted(quotes), n):
            parents = {}

            def root(v):
                while v in parents:
                    v = parents[v]
                return v

            counts = 0
            for a, b in graph:
                if Q.ALL in group:
                    counts += 1
                elif a in group or b in group:
                    counts += (a in group) + (b in group)
                else:
                    i, j = root(a), root(b)
                    if i == j:
                        break
                    parents[j] = i
            else:
                score = sum(quotes[v] for v in group), n, counts, group
                if best is None or score < best:
                    best = score
    return best


def variants(g, extra):
    """All positive tables with this many units on top of the mandatory ones."""
    if len(g) == 1:
        yield (extra + 1,)
        return
    for k in range(extra + 1):
        for tail in variants(g[1:], extra - k):
            yield (k + 1,) + tail


def tables(g, extra):
    groups = {}
    nodes = sorted({v for edge in g for v in edge})
    for vals in variants(g, extra):
        key = tuple(sum(n for edge, n in zip(g, vals) if v in edge) for v in nodes)
        groups.setdefault(key, []).append(vals)
    for totals, options in groups.items():
        yield dict(zip(nodes, totals)), options


def distinguish(g, quotes, options):
    # A subset works iff every feasible table gives a different answer.
    best = None
    for k in range(len(quotes) + 1):
        for group in combinations(sorted(quotes), k):
            cost = sum(quotes[v] for v in group)
            if best is not None and (cost, k) > best[:2]:
                continue
            known = [i for v in group for i, edge in enumerate(g) if v in edge or v == Q.ALL]
            if len({tuple(o[i] for i in known) for o in options}) == len(options):
                rank = cost, k, len(known), group
                if best is None or rank < best:
                    best = rank
    return best


class Queries(unittest.TestCase):
    def setUp(self):
        self.pins = Q.seal(PLAN, EVENTS, SPLITS, CONTEXT)

    def run_case(self, expected, plan=PLAN, events=EVENTS, **opts):
        fixed = dict(**self.pins, context_sha256=CONTEXT, offers=OFFERS, fee_cap="3")
        result = Q.recover(plan, events, **{**fixed, **opts})
        self.assertEqual(result["reason"], expected, result)
        self.assertEqual(result["authorized_actions"], [])
        self.assertEqual(result["decision"], "hold")
        self.assertIsNone(result["bookable_units"])
        self.assertIs(result["provenance_verified"], False)
        self.assertIs(result["transfer_verified"], False)
        if expected not in ("reports_needed", "matches_record"):
            self.assertNotIn("selection", result)
        if expected != "matches_record" or not opts.get("return_table", False):
            self.assertNotIn("allocation", result)
        json.dumps(result)
        return result

    def test_example(self):
        out = example()
        self.assertEqual(out["first"], self.run_case("reports_needed"))
        self.assertEqual(out["second"], self.run_case("matches_record", answers=ANSWER))
        self.assertEqual(out["first"]["selection"], [["event", 4, 1, "2"]])
        self.assertEqual(out["first"]["inferred_rows"], 2)
        result = self.run_case("matches_record", answers=ANSWER, return_table=True)
        self.assertEqual(result["allocation"].encode(), SPLITS)

    def test_repeat_or_conflict(self):
        self.assertEqual(self.run_case("reports_needed", events=reorder(EVENTS)),
                         self.run_case("reports_needed", offers=OFFERS[::-1]))
        extra = EVENTS + b"1,4,0,8,6\n"
        result = self.run_case("matches_record", events=extra, answers=ANSWER)
        self.assertEqual(result["repeated_events"], 1)
        self.run_case("conflicting_event", events=EVENTS + b"1,4,0,8,7\n")

    def test_altered_evidence(self):
        self.run_case("record_pin_required", protected_record_sha256=None)
        self.run_case("invalid_context", context_sha256="A" * 64)
        self.run_case("index_mismatch", context_sha256="0" * 64)
        self.run_case("index_mismatch", protected_index_sha256="f" * 64)
        self.run_case("index_mismatch", protected_record_sha256="a" * 64)
        self.run_case("index_mismatch", index=reorder(self.pins["index"]))
        self.run_case("index_mismatch", plan=reorder(PLAN))
        self.run_case("index_mismatch", events=EVENTS.replace(b",6\n", b",7\n"))

    def test_answers(self):
        self.run_case("answer_coverage", answers=SPLITS)
        self.run_case("answer_coverage", answers=ANSWER.splitlines(keepends=True)[0] + ANSWER.splitlines(keepends=True)[1])
        self.run_case("noncanonical_answers", answers=reorder(ANSWER))
        self.run_case("repeated_allocation", answers=ANSWER + ANSWER.splitlines(keepends=True)[1])
        self.run_case("invalid_units", answers=ANSWER.replace(b",5\n", b",0\n"))
        self.run_case("crossed_scopes", answers=ANSWER.replace(b"1,4,", b"2,4,"))
        self.run_case("inconsistent_answers", answers=ANSWER.replace(b",5\n", b",7\n"))
        # Both rows balance, yet the alternate distribution is not the one sealed.
        self.run_case("record_mismatch", answers=ANSWER.replace(
            b"1,5\n1,4,1,10,2,5", b"1,4\n1,4,1,10,2,6"))

    def test_free_source(self):
        cheap = [["all", 0, 0, "0"]] + OFFERS[:2]
        r = self.run_case("reports_needed", offers=cheap, fee_cap="0")
        self.assertEqual(r["selection"], [cheap[0]])
        self.run_case("matches_record", offers=cheap, answers=SPLITS, fee_cap="0")
        free_group = ["event", 4, 0, "0"]
        r = self.run_case("reports_needed", offers=cheap + [free_group])
        self.assertEqual(r["selection"], [free_group])

    def test_budget_and_absence(self):
        self.run_case("insufficient_offers", offers=[])
        out = self.run_case("above_cap", fee_cap="1")
        self.assertEqual(out["minimum_fee_units"], "2")
        self.run_case("reports_needed", fee_cap="2")
        self.run_case("above_cap", offers=OFFERS[:1], answers=SPLITS)
        with patch.object(Q, "MAX_VISITS", 1):
            self.run_case("search_limit")

    def test_untrusted_offers(self):
        self.run_case("invalid_offers", offers=None)
        self.run_case("invalid_offers", offers=OFFERS * 2)
        self.run_case("repeated_offer", offers=OFFERS + [OFFERS[0]])
        self.run_case("unknown_offer", offers=[["job", 11, 1, "1"]])
        self.run_case("unknown_offer", offers=[["all", 1, 0, "1"]])
        for bad in [["job", True, 1, "1"], ["event", 4, False, "1"], [{}, 4, 1, "2"],
                    ("event", 4, 1, "0"), [], None, ["job", -1, 0, "0"]]:
            self.run_case("invalid_offer", offers=[bad])
        for bad in (None, 1, 0, True, 1.2, "-1", "0.1", "+0", "01", "", "2\n", "3" * 31):
            self.run_case("invalid_fee", offers=[["job", 10, 1, bad]])
            self.run_case("invalid_fee", fee_cap=bad)
        self.run_case("invalid_option", return_table=1)

    def test_original(self):
        bad = [(PLAN, EVENTS, reorder(SPLITS)),
               (PLAN, EVENTS, SPLITS.replace(b",4\n", b",3\n")),
               (PLAN, EVENTS, SPLITS.replace(b",10,", b",11,")),
               (PLAN, EVENTS.replace(b",8,", b",9,"), SPLITS),
               (PLAN.replace(b",8,", b",9,"), EVENTS, SPLITS)]
        for p, e, s in bad:
            with self.assertRaises(ValueError):
                Q.seal(p, e, s, CONTEXT)
        with patch.object(Q, "MAX_LINKS", 3):
            self.run_case("graph_size")
        with patch.object(Q, "MAX_NODES", 3):
            self.run_case("graph_size")

    def test_malformed_pinned_index(self):
        scope, _, sent, _ = Q._read(PLAN, EVENTS)
        index = self.pins["index"]
        for code, bad in [
                ("noncanonical_index", reorder(index)),
                ("incomplete_index", b"".join(index.splitlines(keepends=True)[:2])),
                ("unknown_assignment", index.replace(b",10,", b",20,")),
                ("repeated_allocation", index + index.splitlines(keepends=True)[1]),
                ("invalid_index", index[:-1])]:
            pin = Q._pin(PLAN, scope, sent, bad, CONTEXT, self.pins["protected_record_sha256"])
            self.run_case(code, index=bad, protected_index_sha256=pin)

    def test_one_link_per_job(self):
        e = A.EVENTS + b"\n1,4,0,8,16\n"
        s = A.SPLITS + b"\n1,4,0,10,1,7\n1,4,0,10,2,9\n"
        pins = Q.seal(PLAN, e, s, CONTEXT)
        out = self.run_case("matches_record", events=e, offers=[], return_table=True, **pins)
        self.assertEqual(out["allocation"].encode(), s)
        self.assertEqual(out["selection"], [])
        self.assertEqual(out["minimum_fee_units"], "0")

    def test_boundary(self):
        p = PLAN.replace(b",7\n", b",2\n")
        e = EVENTS.replace(b",6\n", b",2\n").replace(b",10\n", b",9\n")
        s = A.SPLITS + b"\n1,4,0,10,1,1\n1,4,0,10,2,1\n1,4,1,10,1,1\n1,4,1,10,2,8\n"
        r = self.run_case("matches_record", plan=p, events=e, **Q.seal(p, e, s, CONTEXT),
                          offers=[], fee_cap="0", return_table=True)
        self.assertEqual(r["reports"], 0)
        self.assertEqual(r["allocation"].encode(), s)

    def test_flow(self):
        # Equal totals can hide shortages in a subset of recipients' jobs.
        g = ((("event", 1), ("job", 1)), (("event", 1), ("job", 2)),
             (("event", 2), ("job", 2)))
        m = {("event", 1): 4, ("event", 2): 8, ("job", 1): 6, ("job", 2): 6}
        self.assertIsNone(Q._flow(g, m))
        m.update({("job", 1): 3, ("job", 2): 9})
        self.assertIsNotNone(Q._flow(g, m))
        self.assertIsNone(Q._flow(g, m, set(g)))

    def test_small_margins(self):
        nodes = [(s, i + 1, 1) for s in ("event", "job") for i in range(3)]
        for full in (tuple(product(nodes[:2], nodes[3:])),
                     tuple(product(nodes[:3], nodes[3:]))):
            for extra in range(5):
                for m, options in tables(full, extra):
                    quotes = dict(zip(nodes, (4, 1, 0, 1, 2, 3)))
                    quotes = {v: x for v, x in quotes.items() if v in m}
                    expected = distinguish(full, quotes, options)
                    result = Q._smallest(full, quotes, Q._obstructions(full, m))
                    self.assertEqual(result, expected)
                    selected = result[3]
                    for values in options:
                        known = {e: n for e, n in zip(full, values) if any(v in selected for v in e)}
                        self.assertEqual(Q._complete(full, m, known), dict(zip(full, values)))

    def test_coupled_cycles(self):
        # Two left vertices each have one spare unit, but one of the two
        # units must reach the last job. The upper 2x2 is never free to vary
        # while holding reports for the last job and last event fixed.
        a, b, c = [("event", i, 0) for i in range(1, 4)]
        x, y, z = [("job", i, 1) for i in range(1, 4)]
        graph = tuple(product((a, b), (x, y, z))) + ((c, x), (c, y))
        margins = {a: 4, b: 4, c: 3, x: 4, y: 4, z: 3}
        options, = [o for m, o in tables(graph, 3) if m == margins]
        self.assertEqual(len(options), 4)
        fees = {z: 1, c: 1, a: 10, b: 10, x: 10, y: 10}
        self.assertGreater(Q._smallest(graph, fees)[0], 2)
        result = Q._smallest(graph, fees, Q._obstructions(graph, margins))
        self.assertEqual(result, distinguish(graph, fees, options))
        self.assertEqual(result[0], 2)
        for name in ("MAX_PATHS", "MAX_WITNESSES"):
            with patch.object(Q, name, 0):
                with self.assertRaisesRegex(ValueError, "search_limit"):
                    Q._smallest(graph, fees, Q._obstructions(graph, margins))

    def test_all_small_patterns(self):
        nodes = [(s, i, 1) for s in ("event", "job") for i in range(3)]
        full = list(product(nodes[:3], nodes[3:]))
        for mask in range(1, 1 << len(full)):
            g = tuple(e for i, e in enumerate(full) if mask >> i & 1)
            for prices in ([1] * 6, [0] * 6, [1, 8, 2, 4, 1, 0], [4, None, 3, None, 2, None]):
                costs = {v: c for v, c in zip(nodes, prices) if c is not None}
                expect = brute(g, costs)
                if expect is None:
                    with self.assertRaisesRegex(ValueError, "insufficient_offers"):
                        Q._smallest(g, costs)
                else:
                    self.assertEqual(Q._smallest(g, costs), expect)


if __name__ == "__main__":
    unittest.main()
