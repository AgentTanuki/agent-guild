"""Fictional invoices with identical amounts. No wallets, chain calls or Quillet process."""
import copy
import itertools
import json
import subprocess
import sys
import unittest

from sdk.integrations.quillet_match import compare, read_packet


def event(n=1, index=70):
    return dict(tx="0x" + f"{n:064x}", log_index=index, sender="0x" + "aa" * 20,
                recipient="0x" + "cc" * 20, amount_atomic="1250000", chain="eip155:8453",
                token="0x833589fcd6edb6e08f4c7c32d4f71b54bda02913")


def invoice(n):
    return dict(number=f"INV-{n:04d}", id=n, client=dict(id=7, name="Local sample"),
                currency="USDC", total="1.250000", status="sent", payments=[],
                paid="0.000000", amount_due="1.250000")


def link(n, transfer):
    return dict(transfer, number=f"INV-{n:04d}", invoice_id=n, client_id=7)


def payment(reference):
    return dict(id=3, currency="USDC", amount="1.250000", reference=reference,
                invoice=None, method="base", client_id=7)


def packet():
    # Matching the available amount to the first invoice would be wrong.
    return dict(invoices=[invoice(1), invoice(2)], payments=[],
                authenticated_links=[link(1, event()), link(2, event(2))],
                first=[event(2)], second=[event(2)])


class TestInvoices(unittest.TestCase):
    def setUp(self):
        self.p = packet()

    def check(self, *issues):
        snapshot = copy.deepcopy(self.p)
        out = compare(**self.p)
        self.assertEqual(self.p, snapshot)
        self.assertEqual(out["status"], "comparison_only" if issues else "hold_batch")
        self.assertEqual([r["status"] for r in out["results"]], list(issues))
        self.assertTrue(all(set(r) == {"status", "number"} for r in out["results"]))
        for action in ("booking", "payment", "replay", "delivery"):
            self.assertIs(out["authorizes_" + action], False)
        for token in (event(2)["sender"], event()["tx"], event(2)["tx"], "Local sample"):
            self.assertNotIn(token, json.dumps(out))
        return out

    def test_only_second_receipt(self):
        self.check("event_unobserved", "linked_candidate")

    def test_no_links_no_match(self):
        self.p["authenticated_links"] = []
        self.check("missing_link", "missing_link")

    def test_single_amount_without_link(self):
        self.p["invoices"] = [invoice(2)]
        self.p["authenticated_links"] = []
        self.check("missing_link")

    def test_independent_inputs_are_order_insensitive(self):
        for k in ("first", "second"):
            self.p[k].append(event())
        for key in ("invoices", "first", "second", "authenticated_links"):
            self.p[key].reverse()
            self.check("linked_candidate", "linked_candidate")

    def test_shared_event_neither_wins(self):
        for by_order in itertools.permutations(range(1, 3)):
            self.p["authenticated_links"] = [link(n, event(2)) for n in by_order]
            self.check("shared_event", "shared_event")

    def test_two_genuine_logs_in_one_transaction(self):
        pair = [event(44, 12), event(44, 14)]
        self.p.update(first=pair, second=copy.deepcopy(pair),
                      authenticated_links=[link(1, pair[0]), link(2, pair[1])])
        self.check("linked_candidate", "linked_candidate")
        self.p["payments"] = [payment(pair[0]["tx"] + "#12")]
        self.check("reference_used", "linked_candidate")
        self.p["payments"][0]["reference"] = pair[0]["tx"]
        self.check("reference_used", "reference_used")

    def test_prior_use_even_without_invoice_and_different_method(self):
        self.p["payments"] = [dict(payment(event(2)["tx"]), method="other")]
        self.check("event_unobserved", "reference_used")

    def test_different_currency_prior_reference(self):
        self.p["payments"] = [dict(payment(event(2)["tx"] + "#70"), currency="USD")]
        self.check("event_unobserved", "reference_used")

    def test_legacy_reference_not_parseable(self):
        for ref in ("", None, "paid", event(2)["tx"] + "#070", event(2)["tx"] + ":70"):
            self.p["payments"] = [payment(ref)]
            self.check()

    def test_duplicate_history_holds_batch(self):
        r = payment(event(2)["tx"])
        self.p["payments"] = [r, dict(r, id=4, reference=r["reference"] + "#70")]
        self.check()

    def test_missing_global_payment_record(self):
        self.p["invoices"][0]["payments"] = [dict(payment(event(2)["tx"]), invoice="INV-0001")]
        self.check()

    def test_already_paid_and_draft(self):
        for flag in ("paid", "draft", "void"):
            self.p["invoices"][1]["status"] = flag
            self.check("event_unobserved", "out_of_scope")

    def test_partial_is_outside_scope(self):
        item = dict(payment(event(90)["tx"]), amount="0.050000", invoice="INV-0002")
        self.p["payments"] = [item]
        self.p["invoices"][1].update(paid="0.050000", payments=[item], amount_due="1.200000")
        self.check("event_unobserved", "prior_payment")

    def test_a_paid_amount_without_a_reference_can_hide_reuse(self):
        self.p["invoices"][0]["paid"] = "0.100000"
        self.check()

    def test_global_ledger_newer_than_invoices(self):
        self.p["payments"] = [dict(payment(event(89)["tx"]), invoice="INV-0001")]
        self.check()

    def test_number_alias(self):
        self.p["invoices"][0]["number"] = self.p["authenticated_links"][0]["number"] = "INV-00001"
        self.check()

    def test_attached_prior_payment(self):
        r = dict(payment(event(2)["tx"] + "#70"), invoice="INV-0001")
        self.p["payments"] = [r]
        self.p["invoices"][0].update(payments=[r], paid="1.250000", amount_due="0.000000")
        self.check("prior_payment", "reference_used")

    def test_total_conflict(self):
        self.p["invoices"][1]["total"] = "2.000000"
        self.check("event_unobserved", "balance_conflict")

    def test_integer_micro_units_only(self):
        for x in ("01.250000", "1.25", "125e-2", "1.2500000", "9007199254.740992", -1, True, 1.25):
            self.p["invoices"][1]["amount_due"] = x
            self.check()

    def test_wrong_invoice_identity(self):
        for k, v in (("invoice_id", 8), ("client_id", 11), ("amount_atomic", "1250001")):
            self.p["authenticated_links"][1] = dict(link(2, event(2)), **{k: v})
            self.check("event_unobserved", "invoice_conflict")

    def test_different_direction_amount_or_address(self):
        for k, v in (("sender", "0x" + "ff" * 20), ("recipient", "0x" + "dd" * 20),
                     ("amount_atomic", "1250001")):
            self.p["first"], self.p["second"] = [[dict(event(2), **{k: v})] for _ in range(2)]
            self.check("event_unobserved", "transfer_conflict")

    def test_invalid_facts(self):
        for k, v in (("sender", event()["recipient"]), ("recipient", "0x" + "00" * 20),
                     ("chain", "eip155:1"), ("token", "USDC"), ("tx", "0x" + "00" * 32),
                     ("amount_atomic", "0"), ("log_index", True), ("log_index", -1)):
            self.p["first"], self.p["second"] = [[dict(event(2), **{k: v})] for _ in range(2)]
            self.check()

    def test_disagreement(self):
        self.p["second"] = []
        self.check()

    def test_repeated_observation(self):
        self.p["second"] = self.p["first"]
        self.check()

    def test_duplicate_invoice_or_read(self):
        for k in ("first", "second", "authenticated_links", "invoices"):
            self.p = packet()
            self.p[k].append(copy.deepcopy(self.p[k][0]))
            self.check()

    def test_wrong_log(self):
        self.p["authenticated_links"][1]["log_index"] = 0
        self.check("event_unobserved", "event_unobserved")

    def test_truncated_invoice_set(self):
        self.p["invoices"].pop(0)
        self.check()

    def test_case_normalization(self):
        a = event(171)
        self.p["authenticated_links"][1] = link(2, a)
        self.p["first"], self.p["second"] = [a], [dict(a, sender="0x" + "AA" * 20)]
        self.check("event_unobserved", "linked_candidate")
        self.p["payments"] = [payment("0x" + a["tx"][2:].upper())]
        self.check("event_unobserved", "reference_used")

    def test_packet_reader(self):
        data = json.dumps(self.p).encode()
        self.assertEqual(read_packet(data), self.check("event_unobserved", "linked_candidate"))
        for bad in (data[:-1], b'{"first":[],' + data[1:], b"x"*2097153, b"\xff",
                    data.replace(b"70", b"NaN"), b"["*2000 + b"]"*2000):
            self.assertEqual(read_packet(bad)["status"], "hold_batch")

    def test_cli(self):
        for data, code in ((json.dumps(self.p).encode(), 0), (b"[]", 2)):
            r = subprocess.run([sys.executable, "-B", "-m", "sdk.integrations.quillet_match"],
                               input=data, capture_output=True, timeout=10)
            self.assertEqual(r.returncode, code)
            self.assertFalse(r.stderr)
            self.assertFalse(json.loads(r.stdout)["authorizes_booking"])

def retained(n):
    return "0x" + f"{n + 300:064x}"


def keyed():
    data = packet()
    data["first"], data["second"] = [
        [dict(event(n), job_key=retained(n)) for n in (1, 2)] for _ in range(2)
    ]
    data["authenticated_links"] = [link(n, row) for n, row in enumerate(data["first"], 1)]
    return data


def forget_receipts(batch):
    for row in batch["authenticated_links"]:
        row.pop("tx")
        row.pop("log_index")


class TestJobRecovery(unittest.TestCase):
    def setUp(self):
        self.p = keyed()

    def statuses(self, *expected):
        result = compare(**self.p)
        self.assertEqual(result["status"], "comparison_only" if expected else "hold_batch")
        self.assertFalse(result["authorizes_booking"])
        self.assertFalse(result["authorizes_delivery"])
        self.assertFalse(result["authorizes_replay"])
        self.assertFalse(result["authorizes_payment"])
        self.assertEqual([s["status"] for s in result["results"]], list(expected))
        self.assertEqual(set(result["recovered"]),
                         {r["number"] for r in result["results"] if r["status"] == "linked_candidate"})
        return result["recovered"]

    def test_recover_transaction_from_retained_job(self):
        from sdk.integrations.quillet_match import event_digest
        forget_receipts(self.p)
        self.p["first"].reverse()
        expected = {"INV-0001": event_digest(event(1)), "INV-0002": event_digest(event(2))}
        self.assertEqual(self.statuses("linked_candidate", "linked_candidate"), expected)
        self.assertNotEqual(*expected.values())

    def test_reciprocal_swap(self):
        a, b = self.p["authenticated_links"]
        a["tx"], b["tx"] = b["tx"], a["tx"]
        self.statuses("job_conflict", "job_conflict")

    def test_intentionally_omit_correct_event(self):
        forget_receipts(self.p)
        for key in ("first", "second"):
            self.p[key].pop(0)
        self.statuses("event_unobserved", "linked_candidate")

    def test_key_missing_from_a_link(self):
        self.p["authenticated_links"][0].pop("job_key")
        self.statuses("missing_job", "linked_candidate")

    def test_key_missing_from_receipt(self):
        for key in ("first", "second"):
            self.p[key][1].pop("job_key")
        self.statuses("linked_candidate", "job_conflict")

    def test_same_key_claimed_twice(self):
        self.p["authenticated_links"][1]["job_key"] = retained(1)
        self.statuses("shared_job", "shared_job")

    def test_multiple_releases_on_one_job_require_review(self):
        for key in ("first", "second"):
            self.p[key][1]["job_key"] = retained(1)
        self.statuses()

    def test_key_disagreement_across_readers(self):
        self.p["first"][1]["job_key"] = retained(3)
        self.statuses()

    def test_key_scoped_to_escrow(self):
        forget_receipts(self.p)
        self.p["authenticated_links"][1]["sender"] = "0x" + "ff" * 20
        self.statuses("linked_candidate", "event_unobserved")

    def test_empty_key_rejected(self):
        self.p["authenticated_links"][1]["job_key"] = "0x" + "0" * 64
        self.statuses()

    def test_half_reference_rejected(self):
        self.p["authenticated_links"][1].pop("log_index")
        self.statuses()

    def test_prior_payment_blocks_recovered_event(self):
        forget_receipts(self.p)
        self.p["payments"] = [payment(event(2)["tx"])]
        self.statuses("linked_candidate", "reference_used")
