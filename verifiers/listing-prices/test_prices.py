from itertools import permutations, product
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_listing_check import LIMIT, check

RAW = (HERE / "cases.json").read_bytes()
ROWS = json.loads(RAW)["rows"]


def encode(*rows):
    return json.dumps(dict(rows=rows)).encode()


class ListingPrices(unittest.TestCase):
    def inspect(self, raw):
        d = check(raw)
        self.assertIs(d["evidence_verified"], False)
        self.assertEqual(d["decision"], "hold")
        self.assertEqual(d["authorized_actions"], [])
        self.assertNotIn("amount_atomic", str(d))
        self.assertNotIn("target", str(d))
        return d

    def cases(self, *rows):
        d = self.inspect(encode(*rows))
        self.assertEqual(d["reason"], "inspect_exact_terms")
        return [(g["rows"], g["findings"]) for g in d["groups"]]

    def invalid(self, raw):
        d = self.inspect(raw)
        self.assertEqual(d["reason"], "invalid_projection")
        self.assertEqual(d["groups"], [])
        self.assertNotIn("private", str(d))

    def test_public_cases(self):
        self.assertEqual(self.cases(*ROWS), [
            ([0], ["free_with_price"]), ([1], ["variable_terms"]),
            ([2], ["insufficient_terms"]), ([3], ["no_visible_conflict"]),
            ([4], ["no_visible_conflict"]), ([5, 6], ["insufficient_terms"]),
            ([7], ["free_with_challenge_status"]), ([8], ["no_visible_conflict"]),
            ([9], ["no_visible_conflict"]), ([10, 11], ["amounts_differ"])])
        self.assertEqual(check(RAW), check(encode(*ROWS)))

    def test_methods_never_leak(self):
        fixed = dict(ROWS[0], amount_atomic=None)
        for items in permutations((fixed, ROWS[1], ROWS[2])):
            for (_, result), row in zip(self.cases(*items), items, strict=True):
                self.assertEqual(result, [{"GET":"no_visible_conflict", "POST":"variable_terms",
                                          "HEAD":"insufficient_terms"}[row["method"]]])

    def test_entire_target_and_context(self):
        original = ROWS[8]
        for j in ("method", "target", "context"):
            other = dict(original, amount_atomic=8000)
            other[j] = {"method":"GET", "target":99, "context":4}[j]
            self.assertEqual(self.cases(original, other),
                             [([0], ["no_visible_conflict"]), ([1], ["no_visible_conflict"])])
        self.assertEqual(self.cases(original, dict(original, amount_atomic=8000)),
                         [([0,1], ["amounts_differ"])])

    def test_free_then_metered(self):
        free = dict(ROWS[0], amount_atomic=None)
        variable = dict(ROWS[1], method="GET")
        self.assertEqual(self.cases(free, variable),
                         [([0,1], ["free_with_price", "mixed_access", "variable_terms"])])

    def test_probe_status_is_no_proof(self):
        for code in (None, 200, 402):
            unknown = dict(ROWS[5], unpaid_status=code)
            self.assertEqual(self.cases(unknown), [([0], ["insufficient_terms"])])
        self.assertEqual(self.cases(ROWS[6], ROWS[5], dict(ROWS[5], unpaid_status=402)),
                         [([0,1,2], ["free_with_challenge_status", "statuses_differ"])])

    def test_variable_bounds_are_never_quotes(self):
        self.assertEqual(self.cases(ROWS[1], dict(ROWS[1], amount_atomic=9000000)),
                         [([0,1], ["variable_terms"])])
        for n in (0, None):
            self.assertEqual(self.cases(dict(ROWS[3], amount_atomic=n)), [([0], ["insufficient_terms"])])

    def test_all_pairs(self):
        # Metamorphic check on all 1,296 pairs in one scope.
        variants = [dict(ROWS[0], access=a, amount_atomic=n, unpaid_status=s)
                    for a,n,s in product(("unknown","free","paid","variable"), (None,0,1), (None,200,402))]
        for x,y in product(variants, repeat=2):
            result = self.cases(x,y)
            self.assertEqual(result, self.cases(y,x))
            self.assertEqual("free_with_price" in result[0][1],
                             "free" in (x["access"], y["access"]) and
                             1 in (x["amount_atomic"], y["amount_atomic"]))

    def test_extra_field_rejects_batch(self):
        self.invalid(encode(ROWS[0], dict(ROWS[1], url="private")))
        for key in ROWS[0]:
            self.invalid(encode({k:v for k,v in ROWS[0].items() if k != key}))
        self.invalid(b'{"rows":[],"rows":[]}')
        self.invalid(RAW.replace(b'"target":1', b'"target":2,"target":1', 1))

    def test_type_and_range(self):
        for k, values in {
            "target": [True, 0, 65536, "1", 1.0], "context": [False, 0, "", -1, None],
            "method": ["PUT", [], "get", 1, None], "access": [True, "FREE", {}, 2],
            "amount_atomic": [True, -1, 2**63, "100", 0.1, float("nan")],
            "unpaid_status": [True, 402.0, 301, "200", []],
        }.items():
            for x in values:
                self.invalid(encode(dict(ROWS[0], **{k:x})))
        self.cases(dict(ROWS[1], target=65535, context=65535, amount_atomic=2**63-1))

    def test_limits(self):
        for bad in (None, 1, RAW.decode(), b"", b"\xff", b"{}", b"[]", b"["*10000, b"0"*4096,
                    encode(), encode(*([ROWS[1]]*513)), RAW.ljust(LIMIT+1)):
            self.invalid(bad)
        self.assertEqual(self.cases(*([ROWS[0]]*512))[0][0], list(range(512)))
        self.assertEqual(self.inspect(RAW.ljust(LIMIT)), self.inspect(RAW))


if __name__ == "__main__":
    unittest.main()
