"""Offline counterexamples for payout evidence. No network needed or allowed."""
import contextlib
from copy import deepcopy
import io
import unittest
from unittest.mock import patch

from example import T, POSTER, WORKER, bounty, payment, pin, check, examples, word
import agentguild_awards as ag
import public_reader as reader


class Compare(unittest.TestCase):
    def setUp(self):
        self.left, self.right = examples()
        self.entry = self.right["jobs"][0]
        self.tx = self.entry["payment"]["receipt"]
        self.block = self.entry["payment"]["block"]
        self.moved, self.claim = self.tx["logs"]

    def examine(self, *, now=T, pins=None):
        out = ag.compare(self.left, self.right, now=now, pins=pins)
        for flag in ag.AUTHORITY:
            self.assertIs(out[flag], False)
        return out

    def hold(self, **kwargs):
        res = self.examine(**kwargs)
        self.assertEqual(res["state"], "hold")
        self.assertFalse(set(res) & {"rows", "totals", "position"})

    def altered(self, obj, changes):
        original = deepcopy(obj)
        try:
            for k, x in changes.items():
                with self.subTest(key=k):
                    obj.update({k: x})
                    self.hold()
                    obj[k] = original[k]
        finally:
            obj.clear()
            obj.update(original)

    def test_offline_demo(self):
        out = check()
        self.assertTrue(out["synthetic"])
        self.assertEqual([v["state"] for v in out["all_jobs"]["rows"]],
                         ["transfer_matched", "review_award", "needs_receipt",
                          "no_winner", "open_or_pending"])

    def test_net_integers(self):
        res = self.examine()
        self.assertEqual(res["totals"]["allocated"], 54_000_000)
        self.assertEqual(res["totals"]["matched"], 18_000_000)
        self.assertEqual(res["rows"][0]["position"]["log_index"], 9)
        self.assertIs(res["rows"][2]["same_poster"], True)

    def test_fee_rounds_down(self):
        for snap in (self.left, self.right):
            snap["jobs"][1]["bounty"] = bounty(1, 1, gross=1_000_009)
        self.assertEqual(self.examine()["rows"][1]["net"], 900_009)

    def test_arithmetic_must_fit_safe_output(self):
        for snap in (self.left, self.right):
            snap["jobs"][1]["bounty"] = bounty(1, 1, gross=ag.MAX_INT)
        self.hold()

    def test_missing_receipt_keeps_counter_separate(self):
        for snap in (self.left, self.right):
            snap["jobs"][0]["payment"] = None
        result = self.examine()
        self.assertEqual(result["totals"]["matched"], 0)
        self.assertEqual(result["totals"]["without_receipt"], 36_000_000)

    def test_provider_and_chain(self):
        self.altered(self.right, dict(provider=self.left["provider"], chain="0x1", finalized="0x27"))

    def test_height_hash_and_time(self):
        self.altered(self.right["head"], dict(number="0x27", hash=word(999), timestamp=hex(T-1)))

    def test_expired_observation(self):
        self.hold(now=T-1)
        self.hold(now=T+3601)
        self.hold(now=True)
        self.assertEqual(self.examine(now=T+3600)["state"], "observed")

    def test_contradictory_and_malformed_quantities(self):
        for x in (None, True, 40, "040", "0x", "0x00", "0X28", "0x-1", "0x2f\n", "0x"+"1"*64):
            self.right["head"]["number"] = x
            self.hold()

    def test_deliberate_no_claim_capability(self):
        for row in (self.examine(), self.examine(pins={0: pin(0)})):
            self.assertTrue(set(ag.AUTHORITY) <= set(row))
            for item in row["rows"]:
                self.assertFalse(set(item) & {"winner", "recipient", "spec"})
            self.assertNotIn(pin(0)[1], repr(row))

    def test_deployment_profile(self):
        cfg = self.right["config"]
        self.altered(cfg, {k: word(1) for k in cfg})
        for n in (0, 6, 33):
            cfg["bountyCount"] = word(n)
            self.hold()

    def test_completeness(self):
        jobs = self.right["jobs"]
        for bad in (None, jobs[:-1], jobs+[jobs[-1]], jobs[::-1], [jobs[1]]+jobs[1:]):
            self.right["jobs"] = bad
            self.hold()

    def test_no_unsupported_dynamic_payouts(self):
        raw = self.entry["bounty"]
        for bad in (raw+"00", raw[:-2], raw[:-1]+"1", None, "0x", raw.upper()):
            self.entry["bounty"] = bad
            self.hold()

    def test_unknown_terms_and_garbled_job(self):
        raw = self.entry["bounty"]
        for i, n in ((0, 0), (1, 0), (2, 0), (3, 2**160), (4, T), (5, T+1000),
                     (6, 1), (7, 999), (8, T-1800), (9, 19), (10, 0), (11, 0),
                     (12, 0), (13, 5), (14, 0), (15, 0), (16, T+1), (17, 3), (18, 1)):
            start = 2+64*i
            changed = raw[:start]+word(n)[2:]+raw[start+64:]
            with self.subTest(index=i), self.assertRaises(ag.Hold):
                ag.decode_job(changed, T)

    def test_non_winner_gets_no_winner_counter(self):
        self.right["jobs"][3]["claimed"] = word(0)
        self.hold()

    def test_counter_disagrees_with_payment(self):
        self.entry["claimed"] = word(0)
        self.hold()

    def test_partial_and_excess_counters(self):
        for n in (1, 17_999_999, 18_000_001, 2**200):
            self.entry["claimed"] = word(n)
            self.hold()

    def test_readers_must_agree_even_when_evidence_is_plausible(self):
        self.right["jobs"][1]["claimed"] = word(18_000_000)
        self.hold()

    def test_same_amount_different_job_spec(self):
        raw = self.entry["bounty"]
        self.entry["bounty"] = "0x"+word(901)[2:]+raw[66:]
        self.hold()

    def test_local_pins(self):
        selected = self.examine(pins={1: pin(1)})
        self.assertEqual(selected["totals"]["matched"], 0)
        self.assertEqual(selected["totals"]["counter_zero"], 18_000_000)
        self.assertEqual(len(selected["rows"]), 1)
        for pins in ({}, {0: pin(1)}, {1: (pin(1)[0], "0x%040x" % POSTER)}, {True: pin(1)},
                     {-1: pin(0)}, {5: pin(5)}, {3: pin(3)}, {0: list(pin(0))}, []):
            self.hold(pins=pins)

    def test_receipt_constraints(self):
        self.altered(self.tx, dict(status="0x0", to=ag.TOKEN, blockHash=word(3), blockNumber="0x28",
                                  transactionHash=word(999), transactionIndex="0x2", logs=[self.moved]))

    def test_lost_receipt_on_one_side(self):
        self.entry["payment"] = None
        self.hold()

    def test_header_inclusion(self):
        self.altered(self.block, dict(transactions=[], number="0x29", timestamp=hex(T+1), hash=word(540)))
        self.block["transactions"] = [word(815), word(815)]
        self.hold()

    def test_older_than_consensus(self):
        self.block["timestamp"] = hex(T-1901)
        self.hold()

    def test_log_metadata(self):
        for log in (self.moved, self.claim):
            self.altered(log, dict(removed=True, transactionIndex="0x2", blockHash=word(1),
                                  transactionHash=word(2), blockTimestamp=hex(T), blockNumber="0x1",
                                  data=word(17_999_999), address="0x"+"a"*40, logIndex="0xb"))

    def test_wrong_topic_or_order(self):
        for log in (self.moved, self.claim):
            for i, t in enumerate(log["topics"]):
                log["topics"][i] = word(7)
                self.hold()
                log["topics"][i] = t
        self.tx["logs"].reverse()
        self.hold()

    def test_exactly_two_logs(self):
        self.tx["logs"].append(self.claim)
        self.hold()

    def test_agreement_on_unrelated_logs_does_not_qualify(self):
        for snap in (self.left, self.right):
            logs = snap["jobs"][0]["payment"]["receipt"]["logs"]
            logs[0]["topics"][2] = logs[1]["topics"][2] = word(POSTER)
        self.hold()

    def test_duplicate_transaction_or_position(self):
        for other in (payment(2), payment(2, tx=900), payment(2, tx=900, pos=2, log=10)):
            for snap in (self.left, self.right):
                snap["jobs"][2]["payment"] = deepcopy(other)
            self.hold()

    def test_missing_top_level_keys(self):
        for key in list(self.right):
            orig = self.right.pop(key)
            self.hold()
            self.right[key] = orig

    def test_no_wallet_or_extra_controls(self):
        self.right["owner"] = "ignored"
        self.hold()


class ReadScope(unittest.TestCase):
    def test_no_implicit_traffic(self):
        with patch.object(reader, "_post") as fake, contextlib.redirect_stderr(io.StringIO()):
            for args in ([], ["--observe", "other"], ["--url"], ["--private"]):
                self.assertEqual(reader.main(args), 2)
            fake.assert_not_called()

    def test_fixed_methods(self):
        self.assertFalse(reader._allow("eth_sendTransaction", []))
        self.assertFalse(reader._allow("eth_estimateGas", []))
        self.assertFalse(reader._allow("eth_getBalance", []))
        k, p = reader._call("getBounty", "0x28", 2)
        self.assertTrue(reader._allow(k, p))
        for key, value in (("from", ag.TOKEN), ("to", ag.TOKEN), ("value", "0x1"), ("data", "0x12345678")):
            self.assertFalse(reader._allow(k, [{**p[0], key: value}, p[1]]))

    def test_bounded_requests(self):
        with self.assertRaises(ag.Hold):
            reader._call("getBounty", "0x28", ag.MAX_JOBS)
        with self.assertRaises(ag.Hold):
            reader.Reader("https://example.invalid")
        with patch.object(reader, "_post") as fake:
            r = reader.Reader(ag.PROVIDERS[0])
            with self.assertRaises(ag.Hold):
                r.batch([("eth_chainId", [])]*145)
            fake.assert_not_called()

    def test_batch_corruption_stops(self):
        row = dict(jsonrpc="2.0", id=1, result="0x2105")
        for bad in (None, [], [row, row], [row, {**row, "id": True}], [row, {**row, "id": 2, "error": {}}]):
            with patch.object(reader, "_post", return_value=bad) as fake, self.assertRaises(ag.Hold):
                reader.Reader(ag.PROVIDERS[1]).batch([("eth_chainId", [])]*2)
            self.assertEqual(fake.call_count, 1)

    def test_transient_failure_is_not_retried(self):
        buf = io.StringIO()
        with patch.object(reader, "_post", side_effect=TimeoutError("hidden detail")) as fake:
            with contextlib.redirect_stdout(buf):
                self.assertEqual(reader.main(["--observe"]), 1)
        self.assertNotIn("hidden detail", buf.getvalue())
        self.assertIn('"state": "hold"', buf.getvalue())
        self.assertEqual(fake.call_count, 1)

    def test_duplicate_key(self):
        with self.assertRaises(ag.Hold):
            reader._unique([("a", 1), ("a", 2)])

    def test_incomplete_index(self):
        snap = examples()[0]
        for height, error, size in ((39, False, 0), (40, True, 0), (40, False, 100)):
            meta = dict(block=dict(number=height), hasIndexingErrors=error)
            doc = dict(data=dict(_meta=meta, claims=[{}]*size))
            with patch.object(reader, "_post", return_value=doc), self.assertRaises(ag.Hold):
                reader._discovery(snap)

    def test_index_cannot_override_balance(self):
        snap = examples()[0]
        rec = dict(bountyId="1", claimant=pin(1)[1], claimedBlockNumber="39", claimedTxHash=word(8))
        meta = dict(block=dict(number=41), hasIndexingErrors=False)
        with patch.object(reader, "_post", return_value=dict(data=dict(_meta=meta, claims=[rec]))):
            with self.assertRaises(ag.Hold):
                reader._discovery(snap)


if __name__ == "__main__":
    unittest.main()
