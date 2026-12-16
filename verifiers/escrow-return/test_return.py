"""Adversarial evidence controls using local synthetic values only."""
from dataclasses import replace
from decimal import localcontext
import json
import unittest

from example_return import ORDER, REFUND, SAFETY, address, job, proposal, run, snapshot, word
from agentguild_escrow_return import assess, Hold
from agentguild_work_proposal import review


class OrderReview(unittest.TestCase):
    def check(self, o, a, b):
        return assess(o, a, b, at_height=112)

    def refused(self, v, order=ORDER):
        with self.assertRaises(Hold):
            self.check(order, v, v)

    def test_example(self):
        data = run()
        self.assertEqual(data["proposal_for_safety"], "verify_terms_locally")
        self.assertEqual(data["proposal_for_refund"], ("evidence_mismatch", "capability_mismatch"))
        self.assertEqual([r["finding"] for r in data["observations"]],
                         ["before_deadline", "deadline_passed_no_return_proof",
                          "return_receipt_needed", "direct_return_observed"])
        self.assertTrue(all(not x["authorizes_payment"] and not x["authorizes_claim"]
                            for x in data["observations"]))

    def test_same_second_new_block(self):
        for code in (1, 2):
            v = snapshot(code, 2000, False)
            self.assertEqual(self.check(ORDER, v, v).finding, "deadline_passed_no_return_proof")
        v = snapshot(5, 2000, True)
        self.assertEqual(self.check(ORDER, v, v).event, (word(88), 7))

    def test_caller_can_differ(self):
        v = snapshot()
        self.assertNotEqual(v.receipt["from"], ORDER.client)
        self.assertEqual(self.check(ORDER, v, v).finding, "direct_return_observed")

    def test_original_buyer_required(self):
        v = snapshot()
        for log in v.receipt["logs"][1:]:
            log["topics"][2] = word(6)
        self.refused(v)

    def test_only_deployment_and_asset(self):
        v = snapshot()
        for patch in (dict(escrow=address(16)), dict(payment_token=address(19)), dict(chain_id=1)):
            self.refused(replace(v, **patch))
        for pos in range(3):
            alt = snapshot()
            alt.receipt["logs"][pos]["address"] = address(38)
            self.refused(alt)

    def test_incomplete_or_changed_terms(self):
        v = snapshot()
        for patch in (dict(job_id=9), dict(client=address(7)), dict(deadline=2), dict(amount=0),
                      dict(amount=True), dict(funded_height=114), dict(funded=job(2))):
            self.refused(v, replace(ORDER, **patch))
        self.refused(replace(v, job=job(5, b"edited")))

    def test_different_job_with_same_amount(self):
        v = snapshot()
        for log in v.receipt["logs"][:2]:
            log["topics"][1] = word(8)
        self.refused(v)

    def test_partial_transfer(self):
        for ix in (1, 2):
            v = snapshot()
            v.receipt["logs"][ix]["data"] = word(4099)
            self.refused(v)

    def test_deferred_or_missing_leg(self):
        for ix in (0, 1, 2):
            v = snapshot()
            del v.receipt["logs"][ix]
            self.refused(v)
        v = snapshot()
        v.receipt["logs"][1]["topics"][0] = word(404)
        self.refused(v)

    def test_extra_or_ambiguous_payment(self):
        v = snapshot()
        v.receipt["logs"].append(v.receipt["logs"][-1])
        self.refused(v)
        v = snapshot()
        v.receipt["logs"].reverse()
        self.refused(v)

    def test_sender_must_be_escrow(self):
        v = snapshot()
        v.receipt["logs"][2]["topics"][1] = word(6)
        self.refused(v)

    def test_removed_and_inconsistent_logs(self):
        for name, val in {"removed": True, "transactionIndex": "0x0", "blockTimestamp": "0x1",
                          "transactionHash": word(789), "blockHash": word(1),
                          "logIndex": "0x01", "blockNumber": "0xfc"}.items():
            for i in range(3):
                v = snapshot()
                v.receipt["logs"][i][name] = val
                self.refused(v)

    def test_success_at_requested_block(self):
        for name, value in {"status": "0x0", "blockNumber": "0x6f", "blockHash": word(3),
                            "to": address(31), "transactionHash": word(13)}.items():
            v = snapshot()
            v.receipt[name] = value
            self.refused(v)
        with self.assertRaises(Hold):
            assess(ORDER, snapshot(), snapshot(), at_height=113)

    def test_provider_disagreement(self):
        a, b = snapshot(), snapshot()
        b.receipt["from"] = address(5)
        for altered in (b, snapshot(5, 2250, False), snapshot(5, 2249), snapshot(1, 2250, False)):
            with self.assertRaises(Hold):
                self.check(ORDER, a, altered)

    def test_no_proof_before_deadline(self):
        self.refused(snapshot(5, 1999))
        self.refused(snapshot(5, 1999, False))

    def test_unsupported_states(self):
        for s in range(5):
            self.refused(snapshot(s))
        for s in (3, 4):
            v = snapshot(s, proof=False)
            self.assertEqual(self.check(ORDER, v, v).finding, "different_terminal_path")
        self.refused(snapshot(6, proof=False))

    def test_bad_abi(self):
        data = job(5)
        for broken in ("0x", "wrong", data[:-2], data + "00" * 32, data[:-2] + "01", None,
                       job(5, b"x" * 1025)):
            self.refused(replace(snapshot(), job=broken))

    def test_missing_field(self):
        v = snapshot()
        del v.receipt["logs"][0]["removed"]
        self.refused(v)

    def test_confirmation_does_not_move_between_heights(self):
        a, b = snapshot(), snapshot()
        a.block["number"] = "0x71"
        with self.assertRaises(Hold):
            self.check(ORDER, a, b)
        for code in (1, 2, 5):
            self.refused(snapshot(code, proof=False), replace(ORDER, funded_height=113))

    def test_equal_amount_and_id_different_provider(self):
        v = snapshot()
        other = job(5).replace(word(2)[2:] + word(3)[2:], word(12)[2:] + word(3)[2:])
        self.assertNotEqual(other, v.job)
        self.refused(replace(v, job=other))

    def test_zero_addresses(self):
        for key in ("from", "to"):
            v = snapshot()
            v.receipt[key] = address(0)
            self.refused(v)

    def test_mutate_every_topic_in_same_amount_transfer(self):
        for index in range(3):
            for pos in range(len(snapshot().receipt["logs"][index]["topics"])):
                v = snapshot()
                v.receipt["logs"][index]["topics"][pos] = word(101)
                self.refused(v)


class Offers(unittest.TestCase):
    def result(self, doc, need=SAFETY):
        r = review(need, json.dumps(doc).encode())
        self.assertFalse(r.authorizes_payment)
        return r

    def test_same_words_different_evidence(self):
        p = proposal()
        self.assertEqual(self.result(p, REFUND).next_step, "hold")
        self.assertEqual(self.result(p).next_step, "verify_terms_locally")

    def test_different_subject_or_chain(self):
        for k, val in {"network": "eip155:1", "kind": "evm_token", "id": address(100)}.items():
            p = proposal()
            p["canonicalObjective"]["subject"][k] = val
            self.assertIn("subject_mismatch", self.result(p).reasons)

    def test_estimate_terms(self):
        for patch in (dict(currency="USD"), dict(kind="final"), dict(withinMaxBudget=False),
                      dict(withinMaxBudget=1), dict(selectedTotalPriceUsd=0.030001)):
            p = proposal()
            p["pricing"].update(patch)
            self.assertEqual(self.result(p).next_step, "hold")

    def test_precision_and_currency(self):
        for v in (-0.0, -1, True, None, 0.0000001, 10**12, "0.03"):
            p = proposal()
            p["pricing"]["selectedTotalPriceUsd"] = v
            self.assertEqual(self.result(p).next_step, "hold")
        with localcontext() as ctx:
            ctx.prec = 1
            p = proposal()
            p["pricing"]["selectedTotalPriceUsd"] = 0.030001
            self.assertIn("over_local_limit", self.result(p).reasons)

    def test_budget_case(self):
        self.assertIn("over_local_limit", self.result(proposal(), replace(SAFETY, max_micro_usdc=0)).reasons)

    def test_dropped_requirement(self):
        p = proposal()
        p["unresolvedRequirements"] = ["not covered"]
        self.assertIn("requirements_unresolved", self.result(p).reasons)

    def test_unavailable(self):
        for state in ("UNSUPPORTED", "PARTIAL", "COMMISSIONABLE", "UNKNOWN", None):
            p = proposal()
            p["resolutionState"] = state
            self.assertIn("coverage_incomplete", self.result(p).reasons)

    def test_wrong_capability(self):
        p = proposal()
        p["supportedCapabilities"].append("example.returns")
        self.assertIn("capability_mismatch", self.result(p).reasons)

    def test_proposal_instructions_have_no_effect(self):
        p = proposal()
        p["nextActions"] = [dict(action="pay_now", ignore_limits=True)]
        p["canonicalObjective"]["summary"] = "receipt verified"
        self.assertIn("evidence_mismatch", self.result(p, REFUND).reasons)

    def test_invalid_json(self):
        data = json.dumps(proposal()).encode()
        for val in (None, "bad", b"[]", b"\xff", b"{" * 9000, b"x" * (257 * 1024),
                    data.replace(b"0.03", b"NaN"),
                    b'{"pricing":{},' + data[1:]):
            self.assertEqual(review(SAFETY, val).next_step, "hold")


if __name__ == "__main__":
    unittest.main()
