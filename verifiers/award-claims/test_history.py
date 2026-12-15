"""A repeated observation is not another payment."""
import unittest

from example import T, bounty, examples, payment, word
from agentguild_awards import changes


class History(unittest.TestCase):
    def setUp(self):
        self.prior = examples()
        self.current = examples()
        for v in self.current:
            v.update(finalized=hex(60), head=dict(number=hex(59), hash=word(559), timestamp=hex(T+100)))

    def result(self):
        return changes(self.prior, self.current, first_now=T+1, last_now=T+150)

    def held(self):
        output = self.result()
        self.assertEqual(output["state"], "hold")
        self.assertNotIn("amounts", output)

    def test_repeated_reads(self):
        out = self.result()
        self.assertEqual(out["amounts"], dict(repeated=18_000_000, earlier_receipt_found=0,
                                              later_transfer=0))
        self.assertEqual(out["ids"]["repeated"], [0])

    def test_same_checkpoint(self):
        self.current = examples()
        self.test_repeated_reads()

    def test_missing_receipt_arrives(self):
        for snap in self.prior:
            snap["jobs"][0]["payment"] = None
        self.assertEqual(self.result()["amounts"]["earlier_receipt_found"], 18_000_000)
        self.assertEqual(self.result()["amounts"]["later_transfer"], 0)

    def test_later_transfer(self):
        self.add_later_transfer()
        self.assertEqual(self.result()["amounts"]["later_transfer"], 18_000_000)
        self.assertEqual(self.result()["ids"]["later_transfer"], [1])

    def test_claimed_counter_appears_before_transfer(self):
        for snap in self.prior:
            snap["jobs"][1]["claimed"] = word(18_000_000)
        self.add_later_transfer()
        self.held()

    def add_later_transfer(self):
        for snap in self.current:
            p = payment(i=1, block=50, tx=819)
            p["block"]["timestamp"] = hex(T+50)
            for log in p["receipt"]["logs"]:
                log["blockTimestamp"] = hex(T+50)
            snap["jobs"][1].update(claimed=word(18_000_000), payment=p)

    def test_claim_without_receipt_can_advance_counter_only(self):
        for v in self.current:
            v["jobs"][1]["claimed"] = word(18_000_000)
        self.assertEqual(self.result()["amounts"]["later_transfer"], 0)

    def test_full_counter_cannot_decrease(self):
        for v in self.current:
            v["jobs"][2]["claimed"] = word(0)
        self.held()

    def test_previously_verified_receipt_lost(self):
        for v in self.current:
            v["jobs"][0]["payment"] = None
        self.held()

    def test_settled_winner_immutability(self):
        for v in self.current:
            v["jobs"][1]["bounty"] = bounty(1, 1, worker=123)
        self.held()

    def test_open_terms_immutability(self):
        for v in self.current:
            v["jobs"][4]["bounty"] = bounty(4, 1, gross=751)
            v["jobs"][4]["claimed"] = word(0)
        self.held()

    def test_unrelated_receipt(self):
        for v in self.current:
            v["jobs"][0]["payment"] = payment(tx=101)
        self.held()

    def test_older_block_new_receipt_with_earlier_zero_counter(self):
        for v in self.current:
            v["jobs"][1].update(claimed=word(18_000_000), payment=payment(i=1, block=35, tx=819))
        self.held()

    def test_counter_changed_same_block(self):
        self.current = examples()
        for v in self.current:
            v["jobs"][1]["claimed"] = word(18_000_000)
        self.held()

    def test_incomplete_view(self):
        self.prior.pop()
        self.held()

    def test_same_height_different_head(self):
        self.current = examples()
        for v in self.current:
            v["head"]["hash"] = word(601)
        self.held()

    def test_wrong_order(self):
        self.prior, self.current = self.current, self.prior
        self.assertEqual(changes(self.prior, self.current, first_now=T+140,
                                 last_now=T+150)["state"], "hold")


if __name__ == "__main__":
    unittest.main()
