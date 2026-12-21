"""Compare all small naming patterns with an independent permutation oracle."""
import importlib.util
import itertools
import json
import math
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ledger_pairs", HERE / "pairs.py")
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


def sample():
    return json.loads((HERE / "example.json").read_bytes())


def entry(pos, units, event=None):
    return dict(owner="a" if units < 0 else "b", peer="b" if units < 0 else "a",
                delta=units, event=event, at=f"2026-01-02T00:00:00.{pos:06d}Z")


def packet(rows):
    return dict(sample(), current=rows, saved=[dict(r) for r in rows])


class TestPairs(unittest.TestCase):
    def outcome(self, data, reason):
        result = p.inspect(data if type(data) is bytes else json.dumps(data).encode())
        self.assertEqual(result["reason"], reason)
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["authorized_actions"], [])
        self.assertFalse(result["independent_link_verified"] or result["order_verified"])
        self.assertEqual(result["fee_atomic"], "0")
        return result

    def test_reordered_repeat(self):
        d = sample()
        r = self.outcome(d, "multiple_pairings")
        self.assertEqual((r["locators"]["same"], r["assignment_count"]), (6, "2"))
        self.assertEqual([v["credits"] for v in r["pairs"]], [[0, 4], [0, 4], [3]])
        d["current"].reverse()
        self.assertEqual(self.outcome(d, "multiple_pairings")["assignment_count"], "2")

    def test_one_link(self):
        d = sample()
        d["current"][0]["event"] = "id-a"
        self.outcome(d, "multiple_pairings")
        d["current"][2]["event"] = "id-a"
        r = self.outcome(d, "one_pairing")
        self.assertEqual((r["locators"]["newly_tagged"], r["assignment_count"]), (2, "1"))
        self.assertEqual([q["basis"] for q in r["pairs"]],
                         ["forced_by_model", "same_reference", "forced_by_model"])

    def test_one_sided_different_references(self):
        d = sample()
        d["current"][0]["event"] = "left"
        d["current"][2]["event"] = "right"
        r = self.outcome(d, "one_pairing")
        self.assertEqual([q["credits"] for q in r["pairs"]], [[0], [4], [3]])
        self.assertTrue(all(q["basis"] == "forced_by_model" for q in r["pairs"]))

    def test_reference_claims_can_disagree(self):
        options = []
        for other in (0, 4):
            d = sample()
            for i in (2, other):
                d["current"][i]["event"] = "local-a"
            r = self.outcome(d, "one_pairing")
            options.append(r["pairs"][1]["credits"])
        self.assertEqual(options, [[0], [4]])

    def test_many_groups_do_not_cross(self):
        d = packet([entry(1, -2), entry(2, -2), entry(3, 2), entry(4, 2),
                    entry(5, -7), entry(6, -7), entry(7, -7), entry(8, 7), entry(9, 7), entry(10, 7)])
        res = self.outcome(d, "multiple_pairings")
        self.assertEqual(res["assignment_count"], "12")
        self.assertEqual([k["credits"] for k in res["pairs"]], [[2, 3]] * 2 + [[7, 8, 9]] * 3)

    def test_snapshot_expanded_since_first_read(self):
        d = sample()
        d["saved"] = d["saved"][:2]
        res = self.outcome(d, "multiple_pairings")
        self.assertEqual(res["locators"]["same"], 2)
        self.assertEqual(res["assignment_count"], "2")

    def test_sample_is_not_a_population(self):
        d = sample()
        d["coverage"] = "partial"
        r = self.outcome(d, "need_complete_scope")
        self.assertIsNone(r["assignment_count"])
        self.assertFalse(r["pairs"])

    def test_readback_changes(self):
        for k, val in (("peer", "other"), ("delta", 2), ("delta", -1)):
            d = sample()
            d["current"][0][k] = val
            self.assertEqual(self.outcome(d, "check_row_history")["locators"]["changed"], 1)
        for values in (["x", None], ["x", "y"]):
            d = sample()
            d["saved"][1]["event"], d["current"][0]["event"] = values
            self.outcome(d, "check_row_history")

    def test_locator_missing_or_duplicated(self):
        for name in ("saved", "current"):
            d = sample()
            d[name].append(d[name][0])
            self.assertEqual(self.outcome(d, "check_row_history")["locators"]["collisions"], 1)
        d = sample()
        d["current"].pop()
        self.assertEqual(self.outcome(d, "check_row_history")["locators"]["missing"], 1)

    def test_incomplete_or_reversed(self):
        self.outcome(packet([entry(0, -1)]), "no_complete_pairing")
        self.outcome(packet([entry(0, 3), entry(1, -2)]), "no_complete_pairing")
        self.outcome(packet([entry(0, 3), dict(entry(1, -3), peer="other")]), "no_complete_pairing")
        self.outcome(packet([entry(0, -2, "t"), entry(1, 2, "u")]), "no_complete_pairing")

    def test_reused_or_inconsistent_reference(self):
        self.outcome(packet([entry(1, -2, "z"), entry(2, 1, "z")]), "conflicting_reference")
        for s in (-1, 1):
            self.outcome(packet([entry(1, s, "z"), entry(2, s, "z")]), "repeated_reference")

    def test_order_is_never_a_constraint(self):
        # A credit may be observed first. A shared instant on two accounts is allowed.
        for at in (0, 1, 2):
            r = self.outcome(packet([entry(at, 7), entry(1, -7)]), "one_pairing")
            self.assertEqual(r["pairs"], [dict(debit=1, credits=[0], basis="forced_by_model")])

    def test_no_raw_values_in_output(self):
        raw = json.dumps(self.outcome(sample(), "multiple_pairings"))
        for value in ("pool", "leaf", "stone", "2026-01-01", "sample"):
            self.assertNotIn(value, raw)

    def test_malformed_book(self):
        for patch in (dict(schema="other"), dict(scope=2), dict(asset=None), dict(ledger=""),
                      dict(coverage=True), dict(current=[]), dict(saved={}), dict(saved=None)):
            self.outcome(dict(sample(), **patch), "invalid_input")
        for raw in (b'{"x":0,"x":0}', b'[]', b'\xff', b'', b'{}' + b' ' * p.MAX_BYTES,
                    b'[' * 1800 + b']' * 1800, b'{"at":NaN}'):
            self.outcome(raw, "invalid_input")
        raw = json.dumps(sample()).replace('"event": null', '"event": null,"event": null', 1)
        self.outcome(raw.encode(), "invalid_input")

    def test_invalid_rows(self):
        for patch in (dict(delta=0), dict(delta=True), dict(delta=1.0), dict(delta=2**53),
                      dict(delta=-2**53), dict(delta="5"), dict(at="2026-01-01T00:00:00Z"),
                      dict(at="2026-02-30T00:00:00.000000Z"), dict(owner="same", peer="same"),
                      dict(owner="X"), dict(peer="x"*33), dict(event=3), dict(event=""),
                      dict(memo="private"), dict(event="unknown/1")):
            d = sample()
            d["current"][0].update(patch)
            self.outcome(d, "invalid_input")

    def test_dense_and_bound(self):
        d = packet([entry(i, -1) for i in range(64)] + [entry(i, 1) for i in range(64)])
        r = self.outcome(d, "multiple_pairings")
        self.assertEqual(r["assignment_count"], str(math.factorial(64)))
        self.assertEqual([len(a["credits"]) for a in r["pairs"]], [64] * 64)
        d["current"].append(entry(77, -1))
        self.outcome(d, "invalid_input")

    def test_against_all_small_permutations(self):
        cases = 0
        for n in range(1, 5):
            values = [None] + list("abcd"[:n])
            patterns = [v for v in itertools.product(values, repeat=n)
                        if len(set(v) - {None}) == sum(k is not None for k in v)]
            orders = list(itertools.permutations(range(n)))
            for left, right in itertools.product(patterns, repeat=2):
                # A legal bijection never associates two distinct references
                # or splits equal known references across different pairs.
                def legal(order):
                    links = {}
                    for i, j in enumerate(order):
                        if left[i] and right[j] and left[i] != right[j]:
                            return False
                        for key in (left[i], right[j]):
                            if key and links.setdefault(key, i) != i:
                                return False
                    return True
                allowed = [order for order in orders if legal(order)]
                rows = [entry(i, -1, v) for i, v in enumerate(left)]
                rows.extend(entry(i, 1, v) for i, v in enumerate(right))
                reason, count, pairs = p.assignments(rows)
                self.assertEqual(count, len(allowed))
                self.assertEqual(len(pairs), n if count else 0)
                for rec in pairs:
                    possible = sorted({n + perm[rec["debit"]] for perm in allowed})
                    self.assertEqual(rec["credits"], possible)
                cases += 1
        self.assertEqual(cases, 44890)


if __name__ == "__main__":
    unittest.main()
