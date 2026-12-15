"""Fictional, local controls. No public captures or wallet material required."""
import copy
import hashlib
import unittest

from payment_clock import Incomplete, LISTING, RECEIPT, TOKEN, TRANSFER, encode, trace


def digest(items):
    return hashlib.sha256(encode(items)).hexdigest()


def terms(obj, fields):
    obj["payload_hash_recipe"] = {"algorithm": "sha256", "fields": fields}
    obj["payload_hash"] = digest([obj[k] for k in fields])


def scenario():
    addr, src, tx, block = ("0x" + c * width for c, width in (("a", 40), ("b", 40), ("c", 64), ("d", 64)))
    amount = dict(token=TOKEN, amount_atomic="123000", chain_id=8453)
    listing = dict.fromkeys(LISTING)
    listing.update(amount, id=42, listing_id=42, record="/api/listings/42", row="listing-42",
                   title="Toy request", condition="Example", funder="test", funder_address=src,
                   created_at=1000, expiry=40, now=99000, mod_state=None, max_awards=1, max_verifiers=0,
                   state="paid", settlement_version=2, settlement_mode="requester", funding_mode="promise",
                   award_on_timeout=False, commit_nonce="toy")
    terms(listing, LISTING)
    listing["awards"] = [dict(award_id=31, submission_id=11, amount_atomic="123000", awarded_by="requester",
                              verdict_id=None, state="paid", settled_by="receipt", observed_transfer_id=None,
                              settlement_block=None, receipt_id=15, paid_at=15000, ready_at=6700,
                              awarded_at=5000, payable_at=5000, ready_payout_address=addr)]
    sub = dict(id=11, handle="example", award_id=31, created_at=4000, paid=True,
               paid_by_third_party=False, economic_state="paid")
    common = dict(amount, handle=sub["handle"], row=listing["row"], created_at=6500,
                  authorization_verified_at=6500, authorization_verification="valid-at-binding-event", expiry=13)
    row = dict(common, id=7, role="worker", payout_address=addr, receipt_id=15, receipt_source=src,
               tx_hash=tx, record="/api/payout-bindings/7", settled_observed_transfer_id=None)
    for key, item in [("submissions", sub), ("bindings", row)]:
        listing[key] = [item]
        listing[key+"_count"] = listing[key+"_total"] = 1
        listing[key+"_has_more"] = False
    anchor = dict(id=listing["row"], listing_id=42, payload_hash=listing["payload_hash"])
    preimage = f"1f916.payout.v1:example:listing-42:123000:8453:{TOKEN}:{addr}:13"
    auth = dict(common, address=addr, version="1f916.payout.v1", preimage=preimage,
                authorization_hash=hashlib.sha256(preimage.encode()).hexdigest())
    payload = dict.fromkeys(RECEIPT)
    payload.update(amount, version=auth["version"], binding_payload_hash="e"*64, submitter_id=2,
                   docket_id="listing-42", address=addr, tx_hash=tx, transfer_log_index=0,
                   source_address=src, funder_address=src, block_number=9, block_timestamp=11,
                   block_hash=block, finalized_block_number=10, confirmations_at_recording=2,
                   checked_at=14000, created_at=15000, transaction_sender=src)
    receipt = dict(payload, id=15)
    terms(receipt, RECEIPT)
    receipt["payload"] = payload
    binding = dict(auth, id=7, anchor_kind="listing", anchor_role="worker", anchor_at_binding=anchor,
                   anchor_current=anchor.copy(), settled_by="receipt", observed_transfer_id=None, receipt_id=15,
                   now=99999, payload_hash="e"*64, payload=auth, receipt=receipt)
    keys = dict(blockHash=block, blockNumber="0x9", transactionHash=tx, transactionIndex="0x1")
    event = dict(keys, address=TOKEN, removed=False, logIndex="0x0", data="0x"+format(123000, "064x"),
                 topics=[TRANSFER, "0x"+"0"*24+src[2:], "0x"+"0"*24+addr[2:]])
    obs = {"chain": "0x2105", "block": dict(hash=block, number="0x9", timestamp="0xb"),
           "finalized": dict(hash="0x"+"f"*64, number="0xa", timestamp="0xd"),
           "receipt": dict(keys, status="0x1", logs=[event], **{"from": src})}
    return listing, binding, listing["payload_hash"], {"a": obs, "b": copy.deepcopy(obs)}


class TestPaymentClock(unittest.TestCase):
    def setUp(self):
        self.l, self.b, self.pin, self.obs = scenario()

    def call(self):
        return trace(self.l, self.b, self.pin, observations=self.obs)

    def reject(self):
        with self.assertRaises(Incomplete):
            self.call()

    def test_transfer_before_route_expiry_receipt_after(self):
        r = self.call()
        self.assertEqual((r["checked_rpc_inputs"], r["block_to_record_ms"]), (2, 4000))
        self.assertTrue(r["route_after_award"])
        self.assertFalse(r["replay_authorized"])

    def test_plain_history_has_no_rpc_checks(self):
        self.assertEqual(trace(self.l, self.b, self.pin)["checked_rpc_inputs"], 0)

    def test_payment_data_without_job(self):
        self.l.pop("submissions")
        self.reject()

    def test_first_page(self):
        self.l["bindings_has_more"] = True
        self.reject()

    def test_old_price(self):
        self.l["amount_atomic"] = "122999"
        self.reject()

    def test_rehashed_new_terms(self):
        self.l["condition"] = "Something new"
        terms(self.l, LISTING)
        self.reject()

    def test_verifier_receipt(self):
        self.l["bindings"][0]["role"] = "verifier"
        self.reject()

    def test_wrong_worker(self):
        self.l["submissions"][0]["handle"] = "another"
        self.reject()

    def test_ambiguous(self):
        self.l["bindings"].append(dict(self.l["bindings"][0], id=3, receipt_id=None))
        self.l["bindings_count"] = self.l["bindings_total"] = 2
        self.reject()

    def test_payment_without_award(self):
        self.l["awards"].clear()
        self.reject()

    def test_route_after_block(self):
        self.l["awards"][0]["ready_at"] = 14000
        self.reject()

    def test_receipt_before_block(self):
        self.b["receipt"]["created_at"] = 10999
        self.reject()

    def test_bad_payout(self):
        self.l["awards"][0]["ready_payout_address"] = "0x"+"8"*40
        self.reject()

    def test_wrong_anchor(self):
        self.b["anchor_current"]["payload_hash"] = "b"*64
        self.reject()

    def test_payload_does_not_match(self):
        self.b["receipt"]["payload"]["source_address"] = "0x"+"1"*40
        self.reject()

    def test_commitment(self):
        self.b["receipt"]["payload_hash"] = "c"*64
        self.reject()

    def test_no_confusion_between_receipt_and_observer(self):
        self.b["settled_by"] = "observed_transfer"
        self.reject()

    def test_unresolved(self):
        self.l["awards"][0]["state"] = "payable"
        self.reject()

    def test_bool_time(self):
        self.l["created_at"] = True
        self.reject()

    def test_source_count(self):
        del self.obs["a"]
        self.reject()

    def test_chain(self):
        self.obs["a"]["chain"] = "0x1"
        self.reject()

    def test_unfinalized_height(self):
        self.obs["b"]["finalized"]["number"] = "0x8"
        self.reject()

    def test_changed_hash(self):
        self.obs["b"]["block"]["hash"] = "0x"+"e"*64
        self.reject()

    def test_changed_timestamp(self):
        self.obs["b"]["block"]["timestamp"] = "0xc"
        self.reject()

    def test_failed(self):
        self.obs["b"]["receipt"]["status"] = "0x0"
        self.reject()

    def test_log_index(self):
        self.obs["b"]["receipt"]["logs"][0]["logIndex"] = "0x1"
        self.reject()

    def test_repeated_log(self):
        self.obs["b"]["receipt"]["logs"] *= 2
        self.reject()

    def test_removed(self):
        self.obs["a"]["receipt"]["logs"][0]["removed"] = True
        self.reject()

    def test_shifted_amount(self):
        self.obs["a"]["receipt"]["logs"][0]["data"] = "0x"+format(123001, "064x")
        self.reject()

    def test_wrong_sender(self):
        self.obs["a"]["receipt"]["logs"][0]["topics"][1] = "0x"+"f"*64
        self.reject()

    def test_wrong_token(self):
        self.obs["b"]["receipt"]["logs"][0]["address"] = "0x"+"a"*40
        self.reject()


if __name__ == "__main__":
    unittest.main()
