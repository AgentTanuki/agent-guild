"""Independent brute-force comparison on fictional times."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from check import classify, replay


def oracle(match, accepted, reported, encoding, read, basis, comparison):
    def open_at(t):
        return 0 <= t < 20000 or (comparison == "<=" and t == 20000)
    no = "offered" if open_at(read) else "expired-unaccepted"
    if accepted is None:
        return no
    # Re-encode every candidate reading, without using the offset table.
    possible = set()
    for s in range(max(accepted, reported-1000), reported+1001):
        if encoding == "nearest":
            stamp = ((s + 500) // 1000) * 1000
        elif encoding == "floor":
            stamp = (s // 1000) * 1000
        else:
            stamp = s
        if stamp != reported:
            continue
        t = accepted if basis == "accept" else s
        yes = match and accepted >= 0 and s <= read and open_at(t)
        possible.add("held" if yes else no)
    if not possible:
        raise ValueError("no possible event")
    return possible.pop() if len(possible) == 1 else "uncertain"


class Card(unittest.TestCase):
    def test_frozen(self):
        data = (HERE / "card.json").read_bytes()
        result = replay(data)
        self.assertEqual((result["matched"], result["charges"]), (24, 0))
        self.assertEqual(result["states"].count("uncertain"), 3)
        self.assertEqual(result["decision"], "hold")
        for bad in [b"", data+b" ", data.replace(b"20000", b"21000", 1),
                    data.replace(b'["', b'["x', 1), data.replace(b"true", b"1", 1)]:
            with self.assertRaises(ValueError):
                replay(bad)

    def test_cross_product(self):
        valid = rejected = 0
        for accepted in (-1, 0, 18999, 19000, 19500, 19999, 20000, 20001):
            for reported in (0, 19000, 20000, 21000):
                for read in (0, 18000, 19499, 19999, 20000, 20001, 20500, 21000):
                    for rounding in ("nearest", "floor", "exact"):
                        for basis in ("accept", "seen"):
                            for rule in ("<", "<="):
                                for same in (False, True):
                                    args = same, accepted, reported, rounding, read, basis, rule
                                    try:
                                        expected = oracle(*args)
                                    except ValueError:
                                        with self.assertRaises(ValueError):
                                            classify(*args)
                                        rejected += 1
                                    else:
                                        self.assertEqual(classify(*args), expected, args)
                                        valid += 1
        self.assertEqual(valid+rejected, 6144)

    def test_cutoff(self):
        for rule, result in (("<", "expired-unaccepted"), ("<=", "held")):
            self.assertEqual(classify(True, 19000, 20000, "exact", 21000, "seen", rule), result)
        for t, result in [(19999, "held"), (20000, "expired-unaccepted"), (20001, "expired-unaccepted")]:
            self.assertEqual(classify(True, 19000, t, "exact", 21000, "seen", "<"), result)

    def test_same_digits(self):
        args = True, 19000, 20000
        self.assertEqual(classify(*args, "floor", 21000, "seen", "<"), "expired-unaccepted")
        self.assertEqual(classify(*args, "nearest", 21000, "seen", "<"), "uncertain")
        self.assertEqual(classify(*args, "floor", 21000, "seen", "<="), "uncertain")
        self.assertEqual(classify(*args, "nearest", 21000, "accept", "<"), "held")

    def test_read_is_a_separate_gate(self):
        args = True, 19000, 21000, "exact"
        self.assertEqual(classify(*args, 20000, "accept", "<"), "expired-unaccepted")
        self.assertEqual(classify(*args, 21000, "accept", "<"), "held")
        self.assertEqual(classify(*args, 21000, "seen", "<"), "expired-unaccepted")
        self.assertEqual(classify(True, -1, 0, "exact", 0, "seen", "<"), "offered")

    def test_absence(self):
        self.assertEqual(classify(None, None, None, "exact", 20000, "accept", "<"), "expired-unaccepted")
        self.assertEqual(classify(None, None, None, "exact", 20000, "accept", "<="), "offered")
        self.assertEqual(classify(False, 0, 0, "exact", 19999, "accept", "<"), "offered")

    def test_reject_bad_facts(self):
        args = [True, 19000, 20000, "floor", 21000, "seen", "<"]
        for k, value in [(0, None), (0, 1), (1, 21000), (1, "19000"), (1, None),
                         (2, False), (2, 20001), (2, 20000.0), (3, "unknown"),
                         (3, None), (4, -1), (5, "submit"), (6, "=")]:
            row = args.copy()
            row[k] = value
            with self.assertRaises(ValueError):
                classify(*row)
        with self.assertRaises(ValueError):
            classify(None, None, None, "nearest", 19999, "seen", "<")


if __name__ == "__main__":
    unittest.main()
