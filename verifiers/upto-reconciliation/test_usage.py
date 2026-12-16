"""Independent local examples. All identities, amounts, calldata and headers are fictional."""
import copy
import json
import subprocess
import sys
import unittest

import example as ex
from sdk import agentguild_upto as ag


def outcomes(row):
    return [x["outcome"] for x in ag.compare(row)["results"]]


def as_tx(entry, tail=""):
    t = entry["transaction"]
    return {"from": t["sender"], "to": t["contract"], "value": "0x0",
            "blockHash": t["block_hash"], "blockNumber": t["block"],
            "transactionIndex": t["index"], "hash": t["tx"],
            "input": ex.input_data(t["fields"], tail), "chainId": ag.BASE}


def reader(snapshot, tail=""):
    row = snapshot["settlements"][0]

    def call(op, args):
        return {"eth_chainId": snapshot["chain_id"],
                "eth_getBlockByNumber": snapshot["finalized"] if args[0:1] == ["finalized"] else row["block"],
                "eth_getTransactionReceipt": row["receipt"],
                "eth_getTransactionByHash": as_tx(row, tail)}[op]
    return call


def altered(**changes):
    p = ex.packet()
    p["orders"][1].update(**changes)
    return p


def both(p, record):
    for side in ("first", "second"):
        p[side]["settlements"] = [copy.deepcopy(record)]
    return p


class Settlement(unittest.TestCase):
    def setUp(self):
        self.p = ex.packet()
        self.row = self.p["first"]["settlements"][0]
        self.other = self.p["second"]["settlements"][0]

    def held(self, p):
        result = ag.compare(p)
        self.assertEqual(result["status"], "hold_batch")
        self.assertFalse(result["results"])
        self.assertFalse(any(result[k] for k in result if k.startswith("authorizes") or k == "proves_delivery"))

    def test_example_actual_not_cap(self):
        result = ag.compare(self.p)
        self.assertEqual(outcomes(self.p), ["unobserved", "settlement_observed"])
        amount = result["results"][1]
        self.assertEqual((amount["amount_atomic"], amount["unused_ceiling_atomic"]), ("375000", "4625000"))
        self.assertEqual((amount["transaction"], amount["log_index"]), (ex.TX, 7))
        for flag in ("authorizes_booking", "authorizes_payment", "authorizes_replay", "proves_delivery"):
            self.assertIs(result[flag], False)

    def test_exact_maximum(self):
        p = both(self.p, ex.record(ex.order(61), 5000000))
        self.assertEqual(ag.compare(p)["results"][1]["unused_ceiling_atomic"], "0")

    def test_small_unit_and_large_ceiling(self):
        order = self.p["orders"][1]
        order.update(token=ag.OPG, cap=str(2**256-1), nonce=str(2**256-1))
        p = both(self.p, ex.record(order, 1))
        self.assertEqual(ag.compare(p)["results"][1]["unused_ceiling_atomic"], str(2**256-2))

    def test_input_order_independence(self):
        another = ex.record(ex.order(60), 100, tx="0x"+"fd"*32, ordinal=2, index=11)
        self.p["first"]["settlements"].append(another)
        self.p["second"]["settlements"].insert(0, copy.deepcopy(another))
        self.assertEqual([r["amount_atomic"] for r in ag.compare(self.p)["results"]], ["100", "375000"])

    def test_same_owner_nonce_cannot_back_two_orders(self):
        self.assertEqual(outcomes(altered(nonce="60")), ["shared_authorization"]*2)

    def test_same_owner_nonce_cross_token(self):
        self.assertEqual(outcomes(altered(nonce="60", token=ag.OPG)), ["shared_authorization"]*2)

    def test_correct_owner_wrong_nonce(self):
        self.assertEqual(outcomes(altered(nonce="62")), ["unobserved"]*2)

    def test_other_owner(self):
        self.assertEqual(outcomes(altered(payer="0x"+"ab"*20)), ["unobserved"]*2)

    def test_explicit_terms_conflict(self):
        for k, v in dict(pay_to="0x"+"fe"*20, facilitator="0x"+"fa"*20,
                         token=ag.OPG, deadline="1199", valid_after="997", cap="10000000").items():
            with self.subTest(k=k):
                self.assertEqual(outcomes(altered(**{k: v}))[1], "terms_conflict")

    def test_amount_outside_cap(self):
        for raw in (0, 5000001):
            self.held(both(ex.packet(), ex.record(ex.order(61), raw)))

    def test_settlement_outside_window(self):
        for key, n in [("deadline", "999"), ("valid_after", "1001")]:
            order = dict(ex.order(61), **{key: n})
            self.held(both(ex.packet(), ex.record(order, 1)))

    def test_nonce_consumption_collision(self):
        extra = ex.record(ex.order(61), 4321, tx="0x"+"fd"*32, ordinal=2, index=11)
        for part in ("first", "second"):
            self.p[part]["settlements"].append(extra)
        self.held(self.p)

    def test_position_collision(self):
        for ordinal, index in [(1, 10), (2, 6), (2, 7), (2, 8)]:
            extra = ex.record(ex.order(60), 5, tx="0x"+"fd"*32, ordinal=ordinal, index=index)
            p = ex.packet()
            for part in ("first", "second"):
                p[part]["settlements"].append(extra)
            self.held(p)

    def test_different_receipt_for_same_hash(self):
        self.p["second"]["settlements"] = [ex.record(ex.order(61), 5)]
        self.held(self.p)

    def test_different_input_digest(self):
        self.other["transaction"]["input_sha"] = "e"*64
        self.held(self.p)

    def test_same_bad_receipt_in_both(self):
        for k, v in {"from": "0x"+"ed"*20, "to": ex.TOKEN, "status": "0x0", "blockNumber": "0x2",
                     "blockHash": ex.TX, "transactionHash": ex.BLOCK, "transactionIndex": "0x2"}.items():
            with self.subTest(k=k):
                bad = copy.deepcopy(self.row)
                bad["receipt"][k] = v
                self.held(both(ex.packet(), bad))

    def test_extra_or_missing_log(self):
        for positions in ((0,), (1,), (1, 0), (0, 0, 1), (0, 1, 1)):
            bad = copy.deepcopy(self.row)
            logs = bad["receipt"]["logs"]
            bad["receipt"]["logs"] = [logs[i] for i in positions]
            self.held(both(ex.packet(), bad))

    def test_log_data_and_identity(self):
        for i in (0, 1):
            for k, v in dict(data="0x"+ex.word(5), removed=True, logIndex="0x9", address=ex.SENDER,
                             blockTimestamp="0x42", blockHash=ex.TX, topics=[], transactionHash=ex.BLOCK).items():
                with self.subTest(i=i, k=k):
                    bad = copy.deepcopy(self.row)
                    bad["receipt"]["logs"][i][k] = v
                    self.held(both(ex.packet(), bad))

    def test_recipient_topic(self):
        self.row["receipt"]["logs"][0]["topics"][2] = "0x"+ex.word(4)
        self.held(both(ex.packet(), self.row))

    def test_foreign_proxy_and_method(self):
        for k, v in dict(contract=ag.OPG, sender=ag.OPG, selector="0x016c1748").items():
            bad = copy.deepcopy(self.row)
            bad["transaction"][k] = v
            self.held(both(ex.packet(), bad))

    def test_nonzero_address_padding(self):
        t = self.row["transaction"]
        t["fields"] = "0x01"+t["fields"][4:]
        self.held(both(ex.packet(), self.row))

    def test_unknown_or_disallowed_orders(self):
        for change in (dict(network="eip155:1"), dict(token=ex.SENDER), dict(authorization="private"),
                       dict(payer="0x"+"22"*20), dict(payer="0x"+"00"*20), dict(token=ag.PROXY)):
            self.held(altered(**change))

    def test_amount_encoding(self):
        for v in (None, 5, True, "", "+2", "1.", "02", "1e1", "-1", " 1", "٠", str(2**256)):
            self.held(altered(cap=v))

    def test_different_heights_allowed(self):
        self.p["first"]["finalized"].update(number="0x15", hash=ex.TX, timestamp="0x400")
        self.assertEqual(outcomes(self.p)[1], "settlement_observed")

    def test_conflicting_finalized_headers(self):
        self.p["first"]["finalized"]["hash"] = ex.TX
        self.held(self.p)

    def test_unfinalized(self):
        self.p["first"]["finalized"]["number"] = "0xa"
        self.held(self.p)

    def test_unsupported_network(self):
        self.p["second"]["chain_id"] = "0x1"
        self.held(self.p)

    def test_missing_second_view(self):
        self.p["second"]["settlements"].clear()
        self.held(self.p)

    def test_projection_drops_input(self):
        raw = as_tx(self.row)
        self.assertEqual(ag.project(raw), self.row["transaction"])
        self.assertNotIn(raw["input"], json.dumps(ag.project(raw)))

    def test_erc8021_opaque_tail(self):
        marker = "8021"*8
        valid = "a0"+"0001"+"02"+marker
        raw = as_tx(self.row, valid)
        self.assertEqual(ag.project(raw)["fields"], self.row["transaction"]["fields"])
        for tail in ("ff", "00"*21, "000002"+marker, "a0000202"+marker,
                     "a0000101"+marker, valid+"00"):
            with self.assertRaises(ValueError):
                ag.project(as_tx(self.row, tail))
        self.assertEqual(ag.observe(self.p["orders"], [ex.TX], reader(self.p["first"], valid),
                                    reader(self.p["second"]))["status"], "hold_batch")

    def test_dynamic_encoding(self):
        raw = as_tx(self.row)
        body = raw["input"]
        for k, val in (("input", body[:-2]), ("input", body[:-2]+"01"),
                       ("input", body[:586]+ex.word(352)+body[650:]),
                       ("input", body[:650]+ex.word(0)+body[714:]),
                       ("value", "0x1"), ("chainId", "0x1")):
            with self.assertRaises(ValueError):
                ag.project(dict(raw, **{k: val}))

    def test_injected_readers(self):
        result = ag.observe(self.p["orders"], [ex.TX], reader(self.p["first"]), reader(self.p["second"]))
        self.assertEqual(result, ag.compare(self.p))

    def test_injected_reader_fails(self):
        a = reader(self.p["first"])

        def unavailable(*_):
            raise TimeoutError("secret")

        for hashes, b in (([ex.TX], a), ([ex.TX], unavailable), ([ex.BLOCK], reader(self.p["second"])),
                          ([ex.TX]*2, reader(self.p["second"]))):
            result = ag.observe(self.p["orders"], hashes, a, b)
            self.assertEqual(result["status"], "hold_batch")
            self.assertNotIn("secret", json.dumps(result))

    def test_limits_and_shapes(self):
        for v in (None, 0, [], True, {}, dict(self.p, orders=[]), dict(self.p, orders=self.p["orders"]*17),
                  dict(self.p, second=None), dict(self.p, password="no")):
            self.held(v)

    def locator(self, events=None, calls=None):
        base = reader(self.p["first"])

        def call(op, args):
            if calls is not None:
                calls.append((op, args))
            if op == "eth_getLogs":
                return events if events is not None else [self.row["receipt"]["logs"][1]]
            return base(op, args)
        return call

    def test_no_hash(self):
        calls = []
        result = ag.locate(self.p["orders"], 1, 12, self.locator(calls=calls), self.locator())
        self.assertEqual(result, ag.compare(self.p))
        self.assertEqual(calls[2], ("eth_getLogs", [{"address": ag.PROXY,
            "topics": [ag.SETTLED], "fromBlock": "0x1", "toBlock": "0xc"}]))
        for key in ("payer", "pay_to", "facilitator"):
            self.assertNotIn(self.p["orders"][1][key], json.dumps(calls))

    def test_no_hash_requires_two_readers(self):
        reader = self.locator()
        self.assertEqual(ag.locate(self.p["orders"], 1, 10, reader, reader)["status"], "hold_batch")

    def test_short_range_only(self):
        for begin, end in ((0, 1), (1, 101), (12, 11), (True, 4), (1, "a")):
            calls = []
            result = ag.locate(self.p["orders"], begin, end, self.locator(calls=calls), self.locator())
            self.assertEqual(result["status"], "hold_batch")
            self.assertEqual(calls, [])

    def test_lookup_event_outside_range(self):
        for start, end in [(1, 9), (11, 13), (9, 16)]:
            result = ag.locate(self.p["orders"], start, end, self.locator(), self.locator())
            self.assertEqual(result["status"], "hold_batch")

    def test_lookup_rejects_empty_or_duplicate_or_unconfirmed(self):
        event = self.row["receipt"]["logs"][1]
        for events in ([], [event, event], [dict(event, removed=True)], [dict(event, logIndex="0xa")],
                       [dict(event, blockHash=ex.TX)], [dict(event, address=ex.TOKEN)]):
            result = ag.locate(self.p["orders"], 1, 12, self.locator(events), self.locator(events))
            self.assertEqual(result["status"], "hold_batch")

    def test_inconsistent_log_discovery(self):
        event = self.row["receipt"]["logs"][1]
        result = ag.locate(self.p["orders"], 1, 12, self.locator(),
                           self.locator([dict(event, transactionHash=ex.BLOCK)]))
        self.assertEqual(result["status"], "hold_batch")

    def test_strict_cli(self):
        original = json.dumps(self.p).encode()
        for data in (b"{}", b"{", original[:-1]+b',"orders":[]}', b"\xff", b" "*1048577,
                     original[:-1]+b',"orders":NaN}'):
            p = subprocess.run([sys.executable, "-B", "-m", "sdk.agentguild_upto"],
                               input=data, capture_output=True, timeout=8)
            self.assertEqual(p.returncode, 2)
            self.assertEqual(json.loads(p.stdout)["status"], "hold_batch")
            self.assertFalse(p.stderr)


if __name__ == "__main__":
    unittest.main()
