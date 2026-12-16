from itertools import permutations, product
import json
from pathlib import Path
import subprocess
import sys
import unittest

from example import A, B, ar, bundle, examples, result


class Events(unittest.TestCase):
    def read(self, doc, pin):
        r = ar.review(ar.canon(doc), pin)
        self.assertIsNone(r["bookable_units"])
        self.assertIs(r["provisional_can_decrease"], True)
        self.assertIs(r["settlement_confirmed"], False)
        self.assertEqual((r["decision"], r["authorized_actions"]), ("hold", []))
        return r

    def hold(self, doc, pin, reason):
        r = self.read(doc, pin)
        self.assertEqual(r["reason"], reason)
        self.assertIsNone(r["final_units"])
        return r

    def test_control(self):
        r = result({"a": [B, A, B]})
        self.assertEqual(r["provisional_units"], "1000000")
        self.assertEqual(r["final_units"], "1000000")
        self.assertEqual(r["held"], [])
        self.assertEqual([x["log"] for x in r["visible"]], [13, 14])

    def test_peer_destination(self):
        for rows in permutations([B, A, dict(B, destination="other")]):
            r = result({"a": list(rows)})
            self.assertEqual([x["log"] for x in r["visible"]], [13])
            self.assertEqual(r["held"][0]["fields"], ["destination"])
            self.assertEqual((r["provisional_units"], r["final_units"]), ("1", None))

    def test_repeated_amount(self):
        ref = result({"x": [A, B, dict(B, units="1000000")]})
        self.assertEqual((ref["provisional_units"], ref["final_units"]), ("1", None))
        for rows in permutations([B, B, A, dict(B, units="1000000")]):
            self.assertEqual(result({"x": list(rows)}), ref)

    def test_changing_multiple_fields(self):
        r = result({"one": [A, B], "two": [dict(B, direction="out", token="USDC.e", units="2")]})
        self.assertEqual(r["held"][0]["fields"], ["token", "direction", "units"])
        self.assertEqual((r["provisional_units"], r["final_units"]), ("1", None))

    def test_direction(self):
        r = result({"x": [A, B, dict(B, direction="out")]})
        self.assertEqual(r["held"][0]["fields"], ["direction"])

    def test_share_same_log_number_across_transactions(self):
        r = result({"x": [A, dict(A, tx="other-tx")]})
        self.assertEqual(r["final_units"], "2")

    def test_chain_identity(self):
        r = result({"x": [A, dict(A, chain=1, units="8")]})
        self.assertEqual(r["final_units"], "1")

    def test_non_target_side_rows(self):
        for extra in (dict(B, chain=1), dict(B, token="USDC.e"), dict(B, direction="out"),
                      dict(B, destination="shop2")):
            self.assertEqual(result({"x": [A, extra]})["final_units"], "1")

    def test_unrelated_disagreement_does_not_change_target(self):
        one = dict(B, direction="out")
        r = result({"x": [A, one, dict(one, destination="other")]})
        self.assertEqual((r["held"], r["final_units"]), ([], "1"))

    def test_no_matches_never_zero(self):
        for rows in ([], [dict(A, direction="out")]):
            r = self.hold(*bundle({"x": rows}), "no_matching_events")
            self.assertIsNone(r["provisional_units"])

    def test_unknown_finality_cannot_move_money(self):
        for state in ("pending", "removed"):
            early = dict(B, status=state)
            self.assertEqual(result({"x": [early]})["held"][0]["reason"], "not_final")
            self.assertIsNone(result({"x": [early, B]})["final_units"])

    def test_parts_not_received(self):
        d, pin = bundle({"x": [A], "y": [A]})
        d["packets"].clear()
        r = self.hold(d, pin, "missing_parts")
        self.assertEqual(r["missing_parts"], ["x", "y"])
        self.assertIsNone(r["provisional_units"])

    def test_subtotal_can_decrease(self):
        r = examples()
        x, y = r["one_partition"], r["both_partitions"]
        self.assertEqual((x["final_units"], y["final_units"]), (None, None))
        self.assertEqual((x["provisional_units"], y["provisional_units"]), ("1000000", "1"))
        self.assertEqual(x["manifest_sha256"], y["manifest_sha256"])

    def test_sharing_subtotals_loses_dispute(self):
        parts = {"one": [A, B], "two": [A, dict(B, destination="elsewhere")]}
        self.assertEqual(result({"one": parts["one"]})["final_units"], "1000000")
        self.assertEqual(result({"two": parts["two"]})["final_units"], "1")
        self.assertIsNone(result(parts)["final_units"])

    def test_partitioning_invariance(self):
        rows = [A, B, dict(B, units="4"), B, dict(A, log=15, units="30")]
        for assign in product(range(3), repeat=len(rows)):
            parts = {str(n): [] for n in range(3)}
            for r, i in zip(rows, assign):
                parts[str(i)].append(r)
            doc, pin = bundle(parts)
            first = self.hold(doc, pin, "held_events")
            self.assertEqual(first["provisional_units"], "31")
            for order in permutations(doc["packets"]):
                again = self.read(dict(doc, packets=list(order) + [order[0]]), pin)
                self.assertEqual(again, first)

    def test_replica_omission(self):
        parts = {"one": [A, B], "two": [B]}
        self.assertEqual(result(parts)["final_units"], "1000000")
        r = result(parts, "replicas")
        self.assertIsNone(r["final_units"])
        self.assertEqual(r["held"][0]["reason"], "missing_replica")
        self.assertEqual(r["provisional_units"], "999999")

    def test_identical_omission_undetectable(self):
        r = result({"one": [A], "two": [A]}, "replicas")
        self.assertEqual(r["final_units"], "1")
        self.assertFalse(r["settlement_confirmed"])

    def test_one_replica(self):
        self.hold(*bundle({"a": [A]}, "replicas"), "replicas")

    def test_replay_one_reader_never_counts_as_two(self):
        d, p = bundle({"a": [A], "b": [A]}, "replicas")
        d["packets"] = [d["packets"][0]]*16
        r = self.hold(d, p, "missing_parts")
        self.assertEqual(r["visible"], [])
        self.assertEqual(r["held"][0]["reason"], "missing_replica")

    def test_no_first_packet_wins(self):
        d, p = bundle({"a": [A]})
        d["packets"].append(dict(d["packets"][0], rows=[dict(A, units="2")]))
        for _ in range(2):
            self.hold(d, p, "changed_part")
            d["packets"].reverse()

    def test_run_and_part_substitution(self):
        for name in ("run", "part"):
            d, p = bundle({"a": [A]})
            d["packets"][0][name] = "unknown"
            self.hold(d, p, "wrong_packet")

    def test_invalid_fields_no_partial(self):
        for name, value in (("chain", True), ("chain", 0), ("log", -1), ("tx", []),
                            ("direction", None), ("status", "paid"), ("destination", " A"),
                            ("token", "USD\n"), ("log", 2**53), ("tx", "a"*97)):
            d, p = bundle({"a": [A, B]})
            d["packets"][0]["rows"][1] = dict(B, **{name: value})
            self.assertIsNone(self.read(d, p)["provisional_units"])

    def test_duplicate_keys(self):
        d, p = bundle({"a": [A]})
        invalid = ar.canon(d).replace(b'"log":13', b'"log":13,"log":13')
        self.assertEqual(ar.review(invalid, p)["reason"], "duplicate_field")

    def test_malformed_numbers(self):
        for v in ("0", "01", "+1", "１", "-1", "1.00", "1e1", 1, True, "9"*25, None):
            d, p = bundle({"a": [A, B]})
            d["packets"][0]["rows"].append(dict(B, units=v))
            r = self.hold(d, p, "event_fields")
            self.assertIsNone(r["provisional_units"])

    def test_exact_amounts(self):
        x = "9"*24
        r = result({"a": [dict(A, units=x), dict(B, units=x)]})
        self.assertEqual(r["final_units"], str(2*int(x)))

    def test_pin_required(self):
        doc, pin = bundle({"a": [A]})
        for bad in (None, False, "0"*64, pin.upper(), pin[:-1], "test"):
            self.hold(doc, bad, "wrong_manifest")

    def test_foreign_scope(self):
        for name, value in (("chain", 1), ("token", "usd"), ("direction", "out"),
                            ("mode", "trust"), ("destination", ""), ("run", 0)):
            doc, _ = bundle({"x": [B]})
            doc["manifest"][name] = value
            self.hold(doc, ar.digest(doc["manifest"]), "scope")

    def test_manifest_rebound(self):
        d, p = bundle({"a": [A]})
        d["manifest"]["destination"] = "other"
        self.hold(d, p, "wrong_manifest")

    def test_limits(self):
        d, p = bundle({"a": [A]})
        d["packets"] *= 65
        self.hold(d, p, "packets")
        self.hold(*bundle({str(i): [] for i in range(33)}), "parts")
        d, p = bundle({"a": [A]*80})
        d["packets"] *= 55
        self.hold(d, p, "rows")

    def test_bad_input(self):
        for x in (b"", b"x"*1048577, b"\xff", b'[]', b'{"x":Infinity}', b'[1.2]',
                  b'{"hidden":"secret"}', b"["*2000+b"]"*2000, b"9"*4301, ["data"]):
            r = ar.review(x, "0"*64)
            self.assertIsNone(r["final_units"])
            self.assertNotIn("secret", str(r))
            self.assertEqual(r["authorized_actions"], [])

    def test_user_specific_fields_rejected(self):
        d, p = bundle({"a": [A]})
        for item in (d, d["manifest"], d["packets"][0]):
            item["extra"] = "not-returned"
            r = self.hold(d, p, "shape")
            self.assertNotIn("not-returned", str(r))
            del item["extra"]

    def test_cli(self):
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("read.py"))]
        d, p = bundle({"a": [A]})
        for args, status in (([], 1), ([p], 0), (["a"*64], 1)):
            x = subprocess.run(cmd+args, input=ar.canon(d), capture_output=True, timeout=10)
            self.assertEqual(x.returncode, status)
            self.assertIsNone(json.loads(x.stdout)["bookable_units"])


if __name__ == "__main__":
    unittest.main()
