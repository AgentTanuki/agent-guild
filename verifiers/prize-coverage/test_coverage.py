"""Run with python3 -IB test_coverage.py. No network."""
import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import public_read as history
from public_read import ag

DEMO = (HERE / "example.json").read_bytes()
PIN = "36bcc3c4775013f48eba6c59d2c3f80e3ef48fad35e941439ac03c3189a11b93"
BLOCK = "0x" + "d"*64
READERS = ["east", "west"]


def options(**kw):
    return dict(dict(expected_case=PIN, height=45, block_hash=BLOCK, readers=READERS), **kw)


def calculate(x, pin=None, **kw):
    # Re-pin synthetic arrangements so invalid evidence reaches the shape checks.
    if pin is None:
        pin = ag.commitment(x["case"])
    return ag.check(ag.encode(x), **options(expected_case=pin, **kw))


def change_balance(x, n):
    for r in x["observations"]:
        r["balance"] = str(n)


def duplicate(x, mod, parts):
    for r in x["observations"]:
        item = dict(r["transfers"][0], **mod)
        r["transfers"].append(item)
    x["case"]["allocations"].append({"tx": item["tx"], "log": item["log"], "parts": parts})


class Coverage(unittest.TestCase):
    def setUp(self):
        self.x = json.loads(DEMO)
        self.a, self.b = self.x["observations"]
        self.c = self.x["case"]
        self.e = self.a["transfers"][0]
        self.link = self.c["allocations"][0]
        self.p, self.q = self.link["parts"]

    def hold(self, r):
        self.assertEqual((r["decision"], r["authorized_actions"], r["requests_sent"]), ("hold", [], 0))
        for key in ("inputs_authenticated", "settlement_established", "funds_reserved", "liability_complete"):
            self.assertIs(r[key], False)

    def invalid(self, result, reason=None):
        self.hold(result)
        if reason:
            self.assertEqual(result["reason"], reason)
        self.assertNotIn("gap_together", result)
        self.assertNotIn("remaining", result)
        self.assertNotIn("allocated", result)

    def test_exact_split(self):
        r = ag.check(DEMO, **options())
        self.hold(r)
        self.assertEqual(r, calculate(self.x))
        self.assertEqual(ag.commitment(self.c), PIN)
        self.assertEqual(r["remaining"], {"a": "30000000", "b": "20000000"})
        self.assertEqual((r["allocated"], r["outstanding"]), ("50000000", "50000000"))
        self.assertEqual((r["reason"], r["gap_alone"], r["gap_together"]),
                         ("shared_shortfall", "0", "5000000"))

    def test_all_splits_and_boundaries(self):
        # Enumerate every integral split of fifty units between two claims
        # against all post-payment balances of zero through sixty-one.
        self.c["offer"]["amount"] = "10"
        for row in self.c["prior"]:
            row["amount"] = "50"
        for r in self.x["observations"]:
            r["transfers"][0]["amount"] = "50"
        checks = 0
        for left in range(51):
            self.link["parts"] = [dict(line=i, job=j, amount=str(v)) for i, (j, v) in
                                  enumerate([("a", left), ("b", 50-left)]) if v]
            for balance in range(62):
                change_balance(self.x, balance)
                r = calculate(self.x)
                self.hold(r)
                self.assertEqual(r["remaining"], dict(a=str(50-left), b=str(left)))
                self.assertEqual(r["gap_alone"], str(10-balance if balance < 10 else 0))
                self.assertEqual(r["gap_together"], str(60-balance if balance < 60 else 0))
                phase = "fits_listed" if balance >= 60 else (
                    "short_alone" if balance < 10 else "shared_shortfall")
                self.assertEqual(r["reason"], phase)
                if 10 <= balance < 60:
                    bound = 60 - balance
                    minimum = 1 if left >= bound or 50-left >= bound else 2
                    self.assertEqual(r["prior_reduction_to_fit"], str(bound))
                    self.assertEqual(r["min_jobs_to_explain"], minimum)
                else:
                    self.assertIsNone(r["prior_reduction_to_fit"])
                    self.assertIsNone(r["min_jobs_to_explain"])
                checks += 1
        self.assertEqual(checks, 3162)

    def test_one_reference_no_split(self):
        self.link["parts"] = [dict(self.p, amount="50000000")]
        r = calculate(self.x)
        self.assertEqual(r["remaining"], {"a": "0", "b": "50000000"})
        self.invalid(calculate(self.x, PIN), "case_mismatch")

    def test_two_logs_one_tx(self):
        duplicate(self.x, dict(log=4, amount="30000000"), [dict(self.p, amount="30000000")])
        self.b["transfers"].reverse()
        r = calculate(self.x)
        self.assertEqual((r["events"], r["remaining"]), (2, dict(a="0", b="20000000")))
        self.assertEqual(r["reason"], "fits_listed")
        self.hold(r)

    def test_replayed_links(self):
        self.c["allocations"].append(self.link)
        self.invalid(calculate(self.x), "allocation_link")
        self.c["allocations"].clear()
        self.invalid(calculate(self.x), "unlinked")

    def test_payment_from_same_balance_does_not_erase_gap(self):
        x = copy.deepcopy(self.x)
        x["case"]["allocations"].clear()
        for r in x["observations"]:
            r["transfers"].clear()
        change_balance(x, 105000000)
        before, after = calculate(x), calculate(self.x)
        self.assertEqual(before["gap_together"], after["gap_together"])
        self.assertEqual(before["prior_reduction_to_fit"], "5000000")
        self.assertEqual(before["min_jobs_to_explain"], 1)

    def test_unverified_credit(self):
        self.c["prior"][1]["payee"] = None
        self.invalid(calculate(self.x), "beneficiary")
        self.c["prior"][1]["payee"] = "0x" + "9"*40
        self.invalid(calculate(self.x), "beneficiary")
        self.c["allocations"].clear()
        self.a["transfers"].clear()
        self.b["transfers"].clear()
        r = calculate(self.x)
        self.assertEqual((r["outstanding"], r["gap_together"]), ("100000000", "55000000"))

    def test_reused_events_or_impossible_position(self):
        for change, expected in [
            ({}, "event_reuse"), (dict(tx="0x"+"7"*64), "event_reuse"),
            (dict(log=4, hash="0x"+"3"*64), "history"),
            (dict(log=4, block=44, tx="0x"+"8"*64), "history"),
            (dict(log=4, block=44, hash="0x"+"6"*64), "history"),
        ]:
            x = copy.deepcopy(self.x)
            duplicate(x, change, self.link["parts"])
            self.invalid(calculate(x), expected)

    def test_partition(self):
        self.q["line"] = 0
        self.invalid(calculate(self.x), "part_reuse")
        self.q["line"] = 1
        self.q["job"] = "a"
        self.invalid(calculate(self.x), "part_reuse")
        self.q["job"] = "b"
        for s in ["30000001", "29999999"]:
            self.q["amount"] = s
            self.invalid(calculate(self.x), "partition")
        self.q["amount"] = "30000000"
        duplicate(self.x, dict(log=4, amount="20000001"), [dict(self.q, amount="20000001")])
        self.invalid(calculate(self.x), "overallocated")

    def test_used_once(self):
        self.link["log"] = 9
        self.invalid(calculate(self.x), "allocation_link")
        self.link["log"] = 3
        self.c["offer"]["job"] = "a"
        self.invalid(calculate(self.x), "job_reuse")
        self.c["offer"]["job"] = "c"
        self.c["prior"].append(self.c["prior"][0])
        self.invalid(calculate(self.x), "job_reuse")

    def test_case_binding(self):
        for obj, key, value in [
            (self.p, "line", 99), (self.c, "scope_sha256", "5"*64),
            (self.c, "payer", "0x"+"5"*40), (self.c, "from_block", 41),
            (self.c["offer"], "amount", "1"), (self.c["prior"][0], "job", "z")]:
            orig = obj[key]
            obj[key] = value
            self.invalid(calculate(self.x, PIN), "case_mismatch")
            obj[key] = orig

    def test_chain_and_finality(self):
        for obj, k, v in [
            (self.c, "asset", "0x"+"5"*40), (self.c, "network", "eip155:1"),
            (self.a, "asset", "0x"+"5"*40), (self.a, "finalized", 1),
            (self.c, "from_block", 44), (self.c, "from_block", 46),
            (self.a, "hash", "0x"+"6"*64), (self.a, "block", 44),
            (self.e, "block", 46), (self.e, "block", 45), (self.e, "log", True),
            (self.e, "success", 1), (self.e, "removed", 0), (self.e, "removed", True),
            (self.e, "sender", "0x"+"2"*40), (self.e, "asset", "0x"+"2"*40),
            (self.e, "recipient", self.c["payer"]), (self.e, "recipient", "0x"+"0"*40),
            (self.e, "hash", "0x"+"0"*64), (self.e, "tx", "0x"+"0"*64),
            (self.c, "scope_sha256", "0"*64), (self.a, "reader", "west")]:
            old = obj[k]
            obj[k] = v
            self.invalid(calculate(self.x))
            obj[k] = old

    def test_scope_and_agreement(self):
        for args in [dict(readers=["east", "east"]), dict(readers=["east", "south"]),
                     dict(readers="ew"), dict(height=True), dict(block_hash="0x"+"6"*64)]:
            self.invalid(calculate(self.x, **args))
        self.b["balance"] = "55000001"
        self.invalid(calculate(self.x), "disagreement")
        self.b["balance"] = self.a["balance"]
        self.b["transfers"][0]["amount"] = "4"
        self.invalid(calculate(self.x), "disagreement")
        self.x["observations"] = [self.b]
        self.invalid(calculate(self.x), "size")

    def test_integer_boundaries(self):
        for v in [0, True, False, None, {}, [], "00", "+1", "-1", "1.0", "1e0", "01", " 1",
                  "1\n", "\uff11", str(2**256)]:
            self.a["balance"] = v
            self.invalid(calculate(self.x))
        change_balance(self.x, 2**256-1)
        self.assertEqual(calculate(self.x)["gap_together"], "0")
        self.p["amount"] = "0"
        self.invalid(calculate(self.x), "units")

    def test_protocol_limits(self):
        for raw in [None, b"", DEMO*101, b"[", b"null", b"NaN", b"1e3", b"1.0",
                    b'{"data":false,"data":true}', b'[0,-0]', b'1'*6000, b'\xff',
                    b"["*10000 + b"]"*10000, DEMO+b"[]"]:
            self.invalid(ag.check(raw, **options()))
        self.x["note"] = "unknown"
        self.invalid(calculate(self.x), "fields")
        del self.x["note"]
        self.c["prior"] *= 129
        self.invalid(calculate(self.x), "size")

    def test_cli(self):
        for src, code in [(DEMO, 0), (b"{}", 2), (b" "*ag.MAX_BYTES + DEMO, 2)]:
            p = subprocess.run([sys.executable, "-IB", str(HERE / "check.py"), "--case-sha256",
                                PIN, "--height", "45", "--block-hash", BLOCK, "--readers", *READERS],
                               input=src, capture_output=True, timeout=10)
            self.assertEqual(p.returncode, code)
            self.assertEqual(json.loads(p.stdout), ag.check(src, **options()))


def fake_base(tamper=None):
    """Construct synthetic matching responses without contacting any endpoint."""
    d = history.sample()
    points = {r["block"]: r for r in d["checkpoints"]}
    txs = {q["control"]["tx"]: q for q in d["rounds"] if q["control"]}

    def response(method, params):
        if method == "eth_chainId":
            return "0x2105"
        if method == "eth_getBlockByNumber":
            n = max(points) if params[0] == "finalized" else int(params[0], 16)
            x = points[n]
            dt = history.datetime
            day = dt.datetime.fromisoformat(x["at_utc"].replace("Z", "+00:00"))
            return dict(number=hex(n), hash=x["hash"], timestamp=hex(int(day.timestamp())),
                        timestampMs=hex(int(day.timestamp())*1000 + day.microsecond // 1000))
        if method == "eth_call":
            if params[0] != {"to": ag.USDC, "data": "0x70a08231"+"0"*24+d["payer"][2:]}:
                raise AssertionError("balanceOf")
            return "0x%064x" % int(points[int(params[1], 16)]["balance"])
        if method != "eth_getTransactionReceipt":
            raise AssertionError(method)
        row = txs[params[0]]
        c = row["control"]
        common = dict(blockHash=points[c["block"]]["hash"], blockNumber=hex(c["block"]),
                      transactionHash=c["tx"], transactionIndex="0x1")
        ev = dict(common, address=ag.USDC, logIndex=hex(c["log"]), removed=False,
                  data="0x%064x" % int(row["listed"]),
                  topics=[history.TRANSFER, "0x"+"0"*24+d["payer"][2:], "0x"+"0"*24+"8"*40])
        return dict(common, status="0x1", to=ag.USDC, logs=[ev], **{"from": d["payer"]})

    def call(seq):
        results = []
        for op, args in seq:
            r = response(op, args)
            results.append(r if tamper is None else tamper(op, args, r))
        return results
    return call


class HistoricalReplay(unittest.TestCase):
    def test_offline_is_default(self):
        with patch.object(history, "rpc", side_effect=AssertionError("network")):
            x = history.evaluate()
        self.assertEqual(x["public_readers_checked"], 0)
        self.assertEqual(x["decision"], "hold")
        self.assertEqual((x["listed"]["alone_warnings"], x["listed"]["together_warnings"],
                          x["listed"]["paid_despite_warning"]), (0, 2, 1))
        self.assertEqual([i["gap_together"] for i in x["listed"]["rows"][-2:]],
                         ["3374983", "9994933"])
        self.assertEqual(x["calendar"]["alone_warnings"], 1)
        self.assertEqual((x["listed"]["prior_sensitive"], x["calendar"]["prior_sensitive"]), (2, 1))
        self.assertEqual(x["calendar"]["rows"][-1]["gap_alone"], "3374933")
        self.assertEqual(x["markers"]["deadline"], "6625067")

    def test_fixed_reads(self):
        x = history.evaluate([fake_base(), fake_base()])
        self.assertEqual(x["listed"], history.evaluate()["listed"])
        self.assertEqual((x["blocks_per_reader"], x["controls_per_reader"]), (24, 9))

    def test_uncertain_rpc(self):
        for which in ("chain", "stale", "hash", "balance", "status", "amount", "sender",
                      "removed", "wrong_index", "repeat", "beneficiary"):
            def damage(op, args, r):
                if op == "eth_chainId" and which == "chain":
                    return "0x1"
                if op == "eth_call" and which == "balance":
                    return "0x"+"0"*64
                if op == "eth_getBlockByNumber":
                    if which == "stale":
                        r["number"] = "0x1"
                    if which == "hash":
                        r["hash"] = "0x"+"1"*64
                if op == "eth_getTransactionReceipt":
                    log = r["logs"][0]
                    if which == "status":
                        r["status"] = "0x0"
                    if which == "amount":
                        log["data"] = "0x"+"1"*64
                    if which == "sender":
                        log["topics"][1] = log["topics"][2]
                    if which == "removed":
                        log["removed"] = True
                    if which == "wrong_index":
                        log["logIndex"] = "0x999999"
                    if which == "repeat":
                        r["logs"].append(log)
                    if which == "beneficiary":
                        log["topics"][2] = "0x"+"0"*24+"9"*40
                return r
            with self.subTest(which=which), self.assertRaises(ValueError):
                history.evaluate([fake_base(), fake_base(damage)])

    def test_rpc_binding(self):
        one = {"jsonrpc": "2.0", "id": 1, "result": 22}
        two = dict(one, id=2, result=11)
        self.assertEqual(history.decode(ag.encode([two, one]), 2), [22, 11])
        for data in [[one, one], [one], [dict(one, id=True), two], [one, dict(two, error=None)],
                     [one, dict(two, id=3)], [one, dict(two, jsonrpc="1.0")]]:
            with self.assertRaises(ValueError):
                history.decode(ag.encode(data), 2)
        with self.assertRaises(ValueError):
            history.decode(b'[{"id":1,"jsonrpc":"2.0","result":1,"result":2}]', 1)


if __name__ == "__main__":
    unittest.main()
