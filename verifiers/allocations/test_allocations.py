"""Offline checks for the local allocation comparison."""
from hashlib import sha256
import importlib.util
from itertools import permutations, product
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("fixture", Path(__file__).with_name("example.py"))
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
api = demo.api
P, E, A, C = demo.PLAN, demo.TRANSFER, demo.ORIGINAL, demo.CONTEXT


def digest(blob):
    return sha256(blob).hexdigest()


def table(header, *rows):
    return header + b"\n" + b"".join(
        (",".join(str(v) for v in row) + "\n").encode("ascii") for row in rows
    )


def inspect(p=P, e=E, a=None, **args):
    if a is not None:
        args.setdefault("context_sha256", C)
        if "protected_record_sha256" not in args:
            args["protected_record_sha256"] = api.source_digest(p, e, a, C)
    return api.compare(p, e, digest(p), allocation=a, **args)


class TestAllocations(unittest.TestCase):
    def check(self, result, reason):
        self.assertEqual(result["reason"], reason)
        self.assertEqual(result["authorized_actions"], [])
        self.assertEqual(result["decision"], "hold")
        self.assertIsNone(result["bookable_units"])
        for key in ("transfer_verified", "ownership_verified", "source_verified", "coverage_verified"):
            self.assertIs(result[key], False)
        return result

    def test_saved_example(self):
        ex = demo.examples()
        self.check(ex["missing"], "allocation_unknown")
        self.check(ex["retained"], "supplied_allocation_balances")
        self.check(ex["changed"], "record_mismatch")
        self.assertEqual(api.source_digest(P, E, A, C), demo.RECORD_PIN)
        self.assertEqual(digest(b"fictional protected mappings and records"), C)

    def test_equal_total_wrong_places(self):
        p = table(api.PLAN, (1,1,1,1,100), (1,1,2,2,20))
        rows = ((1,1,0,1,60), (1,1,1,1,50), (1,1,2,3,10))
        for extra, copies in [((), 0), ((rows[1],), 1)]:
            for order in permutations(rows + extra):
                d = self.check(inspect(p, table(api.EVENTS, *order)), "recipient_difference")
                self.assertTrue(d["totals_equal"])
                self.assertFalse(d["recipient_totals_equal"])
                self.assertEqual(d["repeated_rows"], copies)
                self.assertEqual(d["event_count"], 3)
                self.assertEqual([(r["recipient"], r["observed_minus_due"]) for r in d["recipients"]],
                                 [(1, "10"), (2, "-20"), (3, "10")])

    def test_conflicts_win_before_totals(self):
        rows = ((1,1,0,1,5), (1,1,0,2,5), (1,2,0,1,5), (1,2,0,1,6))
        for order in permutations(rows):
            d = self.check(inspect(e=table(api.EVENTS, *order)), "conflicting_event")
            self.assertEqual(d["events"], [[1,0], [2,0]])
            self.assertNotIn("recipients", d)

    def test_equal_events_not_equal_keys(self):
        e = table(api.EVENTS, (1,1,0,1,5), (1,1,1,1,5))
        d = self.check(inspect(e=e), "allocation_unknown")
        self.assertEqual(d["event_count"], 2)
        self.assertEqual(d["recipients"][0]["events"], [[1,0], [1,1]])
        self.assertEqual(d["recipients"][0]["if_all_related_unrestricted_split"],
                         dict(assignment=[1,1], event=[1,0], min_units="0", max_units="4"))

    def test_exact_and_conflicting_copies_with_saved_record(self):
        ok = self.check(inspect(e=E+b"1,3,0,1,10\n", a=A,
                                protected_record_sha256=demo.RECORD_PIN), "supplied_allocation_balances")
        self.assertEqual(ok["repeated_rows"], 1)
        self.check(inspect(e=E+b"1,3,0,1,11\n", a=A,
                           protected_record_sha256=demo.RECORD_PIN), "conflicting_event")

    def test_pin_binds_context_and_keys(self):
        key = dict(protected_record_sha256=demo.RECORD_PIN)
        for data in [dict(context_sha256="b"*64), dict(p=P.replace(b",4\n", b",3\n")),
                     dict(e=E.replace(b",0,", b",1,")), dict(e=E.replace(b",10\n", b",11\n"))]:
            self.check(inspect(a=A, **data, **key), "record_mismatch")
        wrong = A.splitlines(keepends=True)
        self.check(inspect(a=wrong[0]+wrong[2]+wrong[1], **key), "record_mismatch")
        self.check(inspect(a=A, context_sha256=None, **key), "invalid_context")

    def test_one_to_many_and_many_to_one(self):
        e = table(api.EVENTS, (1,2,0,1,3), (1,1,0,1,7))
        amounts = table(api.SPLITS, (1,1,0,1,1,4), (1,1,0,2,1,3), (1,2,0,2,1,3))
        pin = api.source_digest(P, e, amounts, C)
        e2 = table(api.EVENTS, (1,1,0,1,7), (1,2,0,1,3))
        d = self.check(inspect(e=e2, a=amounts, protected_record_sha256=pin),
                       "supplied_allocation_balances")
        self.assertEqual(d["allocation_rows"], 3)

    def test_balanced_originals_can_disagree(self):
        e = table(api.EVENTS, (1,1,0,1,5), (1,1,1,1,5))
        a = table(api.SPLITS, (1,1,0,1,1,4), (1,1,0,2,1,1), (1,1,1,2,1,5))
        b = table(api.SPLITS, (1,1,1,1,1,4), (1,1,1,2,1,1), (1,1,0,2,1,5))
        self.check(inspect(e=e, a=b), "supplied_allocation_balances")
        self.check(inspect(e=e, a=a), "supplied_allocation_balances")
        self.check(inspect(e=e, a=b, protected_record_sha256=api.source_digest(P,e,a,C)),
                   "record_mismatch")

    def test_job_differences_despite_equal_grand_total(self):
        a = A.replace(b",4\n", b",5\n").replace(b",6\n", b",5\n")
        d = self.check(inspect(a=a), "allocation_difference")
        self.assertEqual(d["event_deltas"], [])
        self.assertEqual(d["assignment_deltas"],
                         [dict(key=[1,1], allocated_minus_required="1"),
                          dict(key=[2,1], allocated_minus_required="-1")])

    def test_draw_on_same_event_twice(self):
        e = table(api.EVENTS, (1,3,0,1,4), (1,3,1,1,6))
        d = self.check(inspect(e=e, a=A), "allocation_difference")
        self.assertEqual(d["assignment_deltas"], [])
        self.assertEqual(d["event_deltas"],
                         [dict(key=[3,0], allocated_minus_required="6"),
                          dict(key=[3,1], allocated_minus_required="-6")])

    def test_crossed_recipients_despite_matching_units(self):
        p = table(api.PLAN, (1,1,1,2,5), (1,2,1,3,5))
        e = table(api.EVENTS, (1,1,0,2,5), (1,1,1,3,5))
        a = table(api.SPLITS, (1,1,1,1,1,5), (1,1,0,2,1,5))
        self.check(inspect(p,e,a), "different_recipient")

    def test_no_ghost_rows(self):
        self.check(inspect(a=A.replace(b"1,3,", b"1,4,")), "unknown_event")
        self.check(inspect(a=A.replace(b",1,4\n", b",2,4\n")), "unknown_assignment")
        d = self.check(inspect(e=api.EVENTS+b"\n"), "recipient_difference")
        self.assertFalse(d["totals_equal"])
        self.assertEqual(d["event_count"], 0)

    def test_repeats_in_authoritative_tables_fail(self):
        self.check(inspect(p=P+b"1,1,1,1,4\n"), "repeated_assignment")
        self.check(inspect(a=A+b"1,3,0,1,1,4\n", protected_record_sha256=demo.RECORD_PIN),
                   "repeated_allocation")

    def test_protection_required(self):
        for invalid in (None, [], b"0"*64, "a"*64, digest(P).upper(), digest(P)+"\n", 123):
            self.check(api.compare(P, E, invalid), "untrusted_plan")
        for invalid in (None, 0, "a"*65, b"a"*64):
            self.check(inspect(a=A, protected_record_sha256=invalid), "untrusted_record")
        self.check(inspect(context_sha256=C), "missing_record")
        self.check(inspect(protected_record_sha256=demo.RECORD_PIN), "missing_record")

    def test_no_scope_mixing(self):
        self.check(inspect(e=E.replace(b"\n1,", b"\n2,")), "crossed_scopes")
        self.check(inspect(p=P.replace(b"\n1,", b"\n2,", 1)), "crossed_scopes")
        self.check(inspect(a=A.replace(b"\n1,", b"\n2,"), protected_record_sha256=demo.RECORD_PIN),
                   "crossed_scopes")

    def test_restricted_bytes(self):
        for invalid in (b"", "hello", None, bytearray(E), E+b"\n", b"x"*131073, E[:-1],
                        E.replace(b"\n", b"\r\n"), E.replace(b",10", b",10,2"), E[1:]):
            self.check(inspect(e=invalid), "invalid_table")
        self.check(api.compare(None, E, None), "invalid_table")
        self.check(inspect(p=api.PLAN+b"\n"), "empty_table")
        self.check(inspect(a=api.SPLITS+b"\n", protected_record_sha256=demo.RECORD_PIN), "empty_table")

    def test_numeric_forms_and_limits(self):
        for bad in (b"0", b"01", b"1e5", b"1.0", b"-1", b"+1", b"1 ", b"'7'", b" ", b"\x002",
                    "７".encode(), b"1"*31, b"private_value"):
            self.check(inspect(e=E.replace(b",10\n", b","+bad+b"\n")), "invalid_units")
            out = self.check(inspect(e=E.replace(b",3,", b","+bad+b",")), "invalid_label")
            self.assertNotIn("private_value", str(out))
        self.check(inspect(p=P.replace(b",1,1,1,", b",1,0,1,")), "invalid_label")
        self.check(inspect(e=E.replace(b",0,", b",1000000000,")), "invalid_label")
        self.check(inspect(e=E.replace(b",0,", b",00,")), "invalid_label")

    def test_max_export(self):
        n = 10**30-1
        rows = [(999999999,999999999,i,999999999,n) for i in range(api.ROWS)]
        e = table(api.EVENTS, *rows)
        p = table(api.PLAN, *((s,i+1,1,w,v) for s,_,i,w,v in rows))
        d = self.check(inspect(p,e), "allocation_unknown")
        self.assertEqual(d["recipients"][0]["due"], str(api.ROWS*n))
        self.assertEqual(d["event_count"], api.ROWS)
        self.check(inspect(p,e+b"1,1,0,1,1\n"), "invalid_table")

    def test_all_small_two_by_two_splits(self):
        checked = 0
        for total in range(2,13):
            for due, sent in product(range(1,total), repeat=2):
                p = table(api.PLAN, (1,1,1,1,due), (1,2,1,1,total-due))
                e = table(api.EVENTS, (1,1,0,1,sent), (1,1,1,1,total-sent))
                d = self.check(inspect(p,e), "allocation_unknown")
                cell = d["recipients"][0]["if_all_related_unrestricted_split"]
                # Enumerate partitions of each event independently.
                possible = [a for a,b in product(range(sent+1), range(total-sent+1))
                            if a+b == due]
                self.assertEqual([int(cell["min_units"]), int(cell["max_units"])],
                                 [min(possible), max(possible)])
                checked += 1
        self.assertEqual(checked, 506)


if __name__ == "__main__":
    unittest.main()
