from hashlib import sha256
from itertools import permutations
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from demo import fictional, examples, compare, PLAN, PAID


def encode(lines):
    return b"\n".join(lines) + b"\n"


class Review(unittest.TestCase):
    def setUp(self):
        self.plan, self.paid = fictional()
        self.pin = sha256(self.plan).hexdigest()

    def assess(self, observed, plan=None, expected="hidden_swap"):
        data = self.plan if plan is None else plan
        pin = self.pin if plan is None else sha256(data).hexdigest()
        r = compare(data, observed, pin)
        self.assertEqual(r["reason"], expected)
        self.assertEqual(r["decision"], "hold")
        self.assertEqual(r["authorized_actions"], [])
        self.assertFalse(r["transfer_verified"] or r["coverage_verified"])
        self.assertIsNone(r["bookable_units"])
        return r

    def test_hidden_pair(self):
        r = self.assess(self.paid)
        self.assertIs(r["marginal_counts_match"], True)
        self.assertEqual(r["changed"], [[1, 1], [2, 1]])
        self.assertEqual(r["missing"] + r["unexpected"], [])

    def test_all_orders(self):
        h, *rows = self.paid.splitlines()
        for order in permutations(rows):
            self.assertEqual(self.assess(encode([h, *order])), self.assess(self.paid))

    def test_all_recipient_orders(self):
        h, *rows = self.paid.splitlines()
        for role, people in ((1, [21, 22, 23]), (2, [51, 52, 51])):
            for new in set(permutations(people)):
                cols = [line.split(b",") for line in rows]
                for i, row in enumerate(cols):
                    row[3] = str([21, 22, 23][i // 2] if i % 2 == 0 else [51, 52, 51][i // 2]).encode()
                    if i % 2 + 1 == role:
                        row[3] = str(new[i // 2]).encode()
                changed = [[i + 1, role] for i in range(3) if people[i] != new[i]]
                obs = encode([h, *(b",".join(x) for x in cols)])
                r = self.assess(obs, expected="hidden_swap" if changed else "same_supplied_pairs")
                self.assertEqual(r["changed"], changed)

    def test_reference_changes(self):
        r = examples()
        self.assertEqual(r["changed_plan"]["reason"], "untrusted_plan")
        self.assertEqual(r["corrected"]["reason"], "same_supplied_pairs")
        self.assertEqual(r["lost_reference"]["reason"], "same_supplied_pairs")
        for pin in (None, 1, {}, b"no", "0" * 64, "z" * 64, self.pin.upper(), self.pin + "\n"):
            self.assertEqual(compare(self.plan, self.paid, pin)["reason"], "untrusted_plan")

    def test_changed_units(self):
        r = self.assess(self.paid.replace(b",30,", b",31,", 1), expected="different_payouts")
        self.assertFalse(r["marginal_counts_match"])
        self.assertIn([1, 2], r["changed"])

    def test_reuse(self):
        self.assess(self.paid.replace(b",2,2\n", b",1,1\n"), expected="reused_event")
        self.assess(self.paid + self.paid.splitlines()[1] + b"\n", expected="duplicate_slot")
        new = self.plan + self.plan.splitlines()[1] + b"\n"
        self.assess(self.paid, new, "duplicate_slot")

    def test_different_inventory(self):
        r = self.assess(self.paid.replace(b"7,1,2,", b"7,4,2,"), expected="different_slots")
        self.assertEqual(r["missing"], [[1, 2]])
        self.assertEqual(r["unexpected"], [[4, 2]])

    def test_crossed_scopes(self):
        for n in (1, -1):
            self.assess(self.paid.replace(b"\n7,", b"\n8,", n), expected="crossed_scopes")

    def test_size(self):
        for obs in (None, 7, self.paid.decode(), b"", b"a" * 131073, PAID + b"\n",
                    self.paid[:-1], self.paid + b"\n", self.paid.replace(b"\n", b"\r\n"),
                    self.paid.replace(b"7,1,", b"7,,1,")):
            self.assess(obs, expected="invalid_table")
        for arg in (None, 9, b"x" * 131073):
            self.assertEqual(compare(arg, self.paid, self.pin)["reason"], "invalid_table")

    def test_canonical(self):
        for v in (b"00", b"-1", b"+1", b"1.0", b"=1+1", b" 1", b"\x00",
                  b"\xff", b"0", b"01", b"1e6", b'"1"', b"9" * 31):
            self.assess(self.paid.replace(b"7,", v + b",", 1), expected="invalid_label")
            self.assess(self.paid.replace(b",10,", b"," + v + b",", 1), expected="invalid_amount")
        self.assess(self.paid.replace(b",1,1\n", b",1,0\n"))

    def test_rows(self):
        pre = [PLAN]
        post = [PAID]
        for i in range(1, 1026):
            item = f"7,{i},1,9,1".encode()
            pre.append(item)
            post.append(item + f",{i},0".encode())
        self.assess(encode(post[:-1]), encode(pre[:-1]), "same_supplied_pairs")
        self.assess(encode(post), encode(pre[:-1]), "invalid_table")
        self.assess(encode(post[:-1]), encode(pre), "invalid_table")

    def test_receipt_authentication_left_to_caller(self):
        # A unique fabricated position passes this purely structural comparison.
        x = self.paid.replace(b",1,2\n", b",1,7777\n")
        self.assertNotEqual(x, self.paid)
        self.assertEqual(self.assess(x), self.assess(self.paid))


if __name__ == "__main__":
    unittest.main()
