from copy import deepcopy
from itertools import permutations
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from example import EXPORT, HEADER, X, Y, example, compare, run


class Positions(unittest.TestCase):
    def setUp(self):
        self.one, self.two = example(), example(True)
        self.r = self.one["receipts"][0]
        self.l = self.r["logs"]

    def guard(self, outcome):
        for k in ("authorizes_payment","authorizes_replay","authorizes_refund"):
            self.assertIs(outcome[k], False)

    def hold(self, book, rows=EXPORT):
        a = compare(book, rows)
        self.guard(a)
        self.assertEqual(a["state"], "hold")
        self.assertNotIn("orders", a)

    def test_example(self):
        run()

    def test_rows_reversed(self):
        for lines in permutations([X, Y]):
            rows = HEADER + "\n".join(lines)
            for d, gap, repeats in [(self.one, -500, 1), (self.two, 0, 0)]:
                out = compare(d, rows)
                self.guard(out)
                self.assertEqual(out["orders"][0]["gap"], gap)
                self.assertEqual(out["repeats"], repeats)

    def test_injected_repeat(self):
        for i in range(1, 9):
            out = compare(self.two, EXPORT + (X + "\n")*i + (Y + "\n")*i)
            self.assertEqual((out["events"], out["repeats"]), (2, 2*i))
            self.assertEqual(out["orders"][0]["gap"], 0)

    def test_one_bad_row_holds_batch(self):
        for bad in [Y.replace("500", "501"), X.replace("ok","failed"), X.replace("p,", "q,")]:
            for rows in permutations([X,Y,bad]):
                self.hold(self.one, HEADER+"\n".join(rows))

    def test_missing_namespace(self):
        for kind in ["position", "filtered", "", "Block", "receipt_index", "Receipt", "0"]:
            self.hold(self.two, EXPORT.replace("receipt", kind))

    def test_block_index_not_a_position(self):
        self.hold(self.one, EXPORT.replace("block,2", "receipt,2"))
        self.hold(self.one, EXPORT.replace("receipt,1", "block,1"))

    def test_unrelated_event(self):
        self.hold(self.one, HEADER + "R,p,receipt,0,ok,500")

    def test_missing_transfer_row(self):
        self.hold(self.two, HEADER + X)
        self.hold(self.two, HEADER + Y)

    def test_missing_order(self):
        self.one["due"]["S"] = 250
        self.hold(self.one)

    def test_order_reassigned(self):
        self.l[1]["order"] = "S"
        self.hold(self.one)

    def test_opaque_order_ids_and_per_order_imbalances(self):
        self.two["due"] = {"07":600, "7":400}
        logs = self.two["receipts"][0]["logs"]
        logs[1]["order"] = "07"
        logs[2]["order"] = "7"
        a = compare(self.two, HEADER + X.replace("R,", "7,") + "\n" + Y.replace("R,", "07,"))
        self.assertEqual([r["gap"] for r in a["orders"]], [-100, 100])
        self.assertEqual(sum(x["gap"] for x in a["orders"]), 0)
        self.hold(self.two, HEADER + X.replace("R,", "7,") + "\n" + Y.replace("R,", "7,"))

    def test_missing_permission(self):
        for key in ("final", "complete", "success"):
            for v in [False, None, 1, "true"]:
                b = example()
                b["receipts"][0][key] = v
                self.hold(b)

    def test_foreign_scope(self):
        for key in ["asset", "chain", "unit"]:
            self.hold({**self.one, key: "different"})

    def test_position_collision(self):
        self.one["receipts"].append({**self.r, "tx":"another"})
        self.hold(self.one)

    def test_different_blocks(self):
        self.one["receipts"].append({**self.r, "tx":"q", "block":"Y"})
        extra = EXPORT + X.replace("p,", "q,")
        a = compare(self.one, extra)
        self.assertEqual((a["events"],a["repeats"],a["orders"][0]["gap"]), (2,1,0))

    def test_conflicting_fork(self):
        self.one["receipts"].append({**self.r, "block":"Y"})
        self.hold(self.one)

    def test_duplicate_receipt(self):
        self.one["receipts"].append(deepcopy(self.r))
        self.hold(self.one)

    def test_malformed_rows(self):
        for rows in [None, "", "order,tx,i", HEADER, EXPORT + "\n", EXPORT + X + ",extra",
                     EXPORT + '"unterminated', EXPORT + "\x00", EXPORT.replace("tx","tx "),
                     EXPORT.replace("\n","\r"), b"bytes", EXPORT + "x"*1_000_000]:
            self.hold(self.one, rows)

    def test_bad_ordinal(self):
        for s in ["0.0", "01", "-1", "+1", "1e0", "0x1", "2", "１", "1 ", "", "9"*78]:
            self.hold(self.one, EXPORT.replace("receipt,1,", "receipt,"+s+","))

    def test_bad_amount(self):
        for s in ["0", "-1", "0.0005", "0500", " 500", "5e2", "0x1f4", "5_00", "=500", "9"*79]:
            self.hold(self.one, EXPORT.replace("500",s))

    def test_bad_order_total(self):
        for s in [0, -1, 2**256, 500.0, "500", True]:
            self.hold({**self.one, "due":{"R":s}})

    def test_bad_block_index(self):
        for x in [-1, 0, 1, 3, 2.0, True, 2**53]:
            self.l[1]["block_index"] = x
            self.hold(self.one)

    def test_bad_log_shape(self):
        for x in [None, {}, "x", {"block_index":2,"unrelated":False},
                  {"block_index":2,"unrelated":True,"atomic":10,"order":"R"}]:
            self.l[1] = x
            self.hold(self.one)

    def test_extra_field(self):
        self.one["private"] = "x"
        self.hold(self.one)

    def test_zero_ordinal(self):
        self.r["logs"] = self.l[1:]
        a = compare(self.one, EXPORT.replace("receipt,1", "receipt,0"))
        self.assertEqual(a["events"],1)

    def test_missing_map(self):
        for s in [None, False, {}, {"receipts":[]}, dict(self.one,receipts=[])]:
            self.hold(s)

    def test_paid_overflow(self):
        cap = 2**256 - 1
        self.two["receipts"][0]["logs"][1]["atomic"] = cap
        self.hold(self.two, HEADER + X + "\n" + Y.replace("500",str(cap)))

    def test_frozen_source(self):
        before = deepcopy(self.two)
        compare(self.two, EXPORT.replace("\n","\r\n"))
        self.assertEqual(self.two, before)


if __name__ == "__main__":
    unittest.main()
