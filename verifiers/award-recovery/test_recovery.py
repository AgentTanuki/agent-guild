"""Fictional records only. No network, wallet or seller access."""
import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from example import encode, run, sample, tool


class AwardRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = sample()
        self.expected = self.fixture["award"]
        self.obs = self.fixture["observation"]
        self.inputs = (encode(self.expected), encode(self.obs), encode(self.obs))
        self.sig = self.obs["signature"]
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def held(self, r, code=None):
        self.assertEqual(r["state"], "hold")
        self.assertEqual(r["new_observations"], 0)
        self.assertNotIn("facts", r)
        for k in tool.NO:
            self.assertIs(r[k], False)
        if code:
            self.assertEqual(r["reason"], code)

    def change(self, fn):
        x = deepcopy(self.obs)
        fn(x["result"]["meta"])
        # Even unanimous execution views must account for the signed operation.
        self.held(tool.record(self.db, self.inputs[0], encode(x), encode(x)))

    def test_example(self):
        self.assertEqual(run()["new_observations"], [1, 0, 0])

    def test_observed(self):
        r = tool.compare(*self.inputs)
        self.assertEqual(r["listing"], "not_supplied")
        self.assertEqual(r["facts"]["retained_usdc"], "999000")
        self.assertEqual(r["facts"]["change_lamports"], "-106")
        self.assertNotIn("new_observations", r)
        self.assertFalse(any(r[k] for k in tool.NO))

    def test_equal_value_other_worker(self):
        b = dict(self.expected, worker=self.fixture["other_equal_worker"])
        self.held(tool.compare(encode(b), *self.inputs[1:]), "other_worker")

    def test_pinned_context(self):
        for k, v in (("genesis", "wrong"), ("program", tool.MINT), ("mint", tool.TOKEN),
                     ("compliance", tool.ATA), ("worker", tool.CONFIG), ("payout_root", "4"*64),
                     ("vault", tool.MINT), ("escrow", tool.MINT), ("gross_usdc", "998999"),
                     ("gross_usdc", "0999000"), ("gross_usdc", 999000), ("gross_usdc", "0"),
                     ("through_slot", 117), ("from_slot", 119), ("through_slot", True),
                     ("from_slot", 0), ("extra", False)):
            with self.subTest(field=k, value=v):
                self.held(tool.compare(encode(dict(self.expected, **{k:v})), *self.inputs[1:]))

    def test_missing_fields(self):
        for k in self.expected:
            b = {j:v for j,v in self.expected.items() if j != k}
            self.held(tool.compare(encode(b), *self.inputs[1:]))

    def test_signed_data(self):
        for index in (1, 66, 130, 200, -1):
            x = deepcopy(self.obs)
            raw = bytearray(base64.b64decode(x["result"]["transaction"][0]))
            raw[index] ^= 1
            x["result"]["transaction"][0] = base64.b64encode(raw).decode()
            self.held(tool.compare(self.inputs[0], encode(x), encode(x)))

    def test_bad_wire(self):
        for value in ("!", "", "AA==", "AAAA", "x"*1645, 0, False, {}):
            x = deepcopy(self.obs)
            x["result"]["transaction"][0] = value
            self.held(tool.compare(self.inputs[0], encode(x), encode(x)))

    def test_execution_failure(self):
        for k, v in (("status", None), ("err", "failed"), ("fee", 7), ("loadedAddresses", {}),
                     ("innerInstructions", []), ("postBalances", []), ("preTokenBalances", [])):
            self.change(lambda m: m.update({k:v}))

    def test_wrong_chain_or_finality(self):
        for k, v in (("commitment","confirmed"),("signature","1"*64),
                     ("genesis",tool.MINT),("result",None)):
            x = encode(dict(self.obs, **{k:v}))
            self.held(tool.compare(self.inputs[0], x, x))

    def test_wrong_index_or_trace(self):
        for field, value in (("index",1), ("index",False), ("instructions",[])):
            self.change(lambda m: m["innerInstructions"][0].update({field:value}))
        for index in (0,1,2):
            for k, v in (("accounts",[]),("programIdIndex",7 if index else 8),
                         ("stackHeight",1),("data","11")):
                self.change(lambda m: m["innerInstructions"][0]["instructions"][index].update({k:v}))

    def test_balance_conservation(self):
        for k in ("preBalances", "postBalances"):
            for i in range(13):
                self.change(lambda m: m[k].__setitem__(i, m[k][i]+1))
        for k in ("preTokenBalances", "postTokenBalances"):
            for i in (0,1):
                for field, value in (("owner", tool.PROGRAM), ("accountIndex", True),
                                     ("mint", tool.TOKEN), ("programId", tool.PROGRAM)):
                    self.change(lambda m: m[k][i].update({field:value}))
                for field, value in (("amount","1"),("amount","+0"),("decimals",9)):
                    self.change(lambda m: m[k][i]["uiTokenAmount"].update({field:value}))

    def test_balance_in_a_different_account(self):
        def shifted(m):
            m["postBalances"][0] -= 1
            m["postBalances"][1] += 1
        self.change(shifted)

    def test_extra_or_duplicate_token_position(self):
        self.change(lambda m: m["postTokenBalances"].append(m["postTokenBalances"][0]))

    def test_two_individually_plausible_snapshots(self):
        x = deepcopy(self.obs)
        x["result"]["slot"] += 1
        self.held(tool.compare(*self.inputs[:2], encode(x)), "views_disagree")
        x = deepcopy(self.obs)
        for side in ("preBalances","postBalances"):
            x["result"]["meta"][side][1] += 1
        self.held(tool.compare(*self.inputs[:2], encode(x)), "views_disagree")

    def test_diagnostics_and_token_list_order(self):
        x = deepcopy(self.obs)
        x["result"]["meta"]["logMessages"] = ["non-binding"]
        x["result"]["meta"]["postTokenBalances"].reverse()
        self.assertEqual(tool.compare(*self.inputs[:2], encode(x))["state"], "observed")

    def test_invalid_input(self):
        for data in (False, {}, None, b"", b"[]", b"\xff", b'{"one":0,"one":0}',
                     b'{"n":NaN}', b'{"n":Infinity}', b" "*262145, b"["*1300+b"]"*1300):
            self.held(tool.compare(data, *self.inputs[1:]))
            self.held(tool.compare(*self.inputs[:2], data))

    def test_conflicting_listing(self):
        self.held(tool.record(self.db, *self.inputs, listing_signature="1"*64), "conflicting_listing")
        self.assertEqual(tool.record(self.db, *self.inputs)["new_observations"], 1)

    def test_replay_before_and_after_listing(self):
        for supplied, new, ever in ((None,1,False), (None,0,False), (self.sig,0,True),
                                    (self.sig,0,True), (None,0,True)):
            r = tool.record(self.db, *self.inputs, listing_signature=supplied)
            self.assertEqual(r["new_observations"], new)
            self.assertIs(r["ever_matched_listing"], ever)

    def test_listing_arrives_before_private_search(self):
        self.assertEqual(tool.record(self.db,*self.inputs,listing_signature=self.sig)["new_observations"],1)
        r = tool.record(self.db,*self.inputs)
        self.assertTrue(r["ever_matched_listing"])
        self.assertEqual(r["new_observations"],0)

    def test_conflict_does_not_change_journal(self):
        tool.record(self.db,*self.inputs)
        x = deepcopy(self.obs)
        x["result"]["slot"] += 1
        self.held(tool.record(self.db,self.inputs[0],encode(x),encode(x),
                              listing_signature=self.sig),"journal_conflict")
        r = tool.record(self.db,*self.inputs)
        self.assertFalse(r["ever_matched_listing"])
        self.assertEqual(r["new_observations"],0)

    def test_conflicting_existing_reference(self):
        tool.record(self.db,*self.inputs)
        self.db.execute("UPDATE ag_full_claim_v1 SET award=?", ("f"*64,))
        self.db.commit()
        self.held(tool.record(self.db,*self.inputs),"journal_conflict")

    def test_caller_transaction_is_not_committed_or_rolled_back(self):
        self.db.execute("BEGIN")
        self.held(tool.record(self.db,*self.inputs),"busy_connection")
        self.assertTrue(self.db.in_transaction)

    def test_bad_connection(self):
        self.held(tool.record(None,*self.inputs))
        self.db.close()
        self.held(tool.record(self.db,*self.inputs))

    def test_no_write_access(self):
        self.db.execute("PRAGMA query_only=1")
        self.held(tool.record(self.db,*self.inputs), "journal_unavailable")
        self.assertFalse(self.db.in_transaction)

    def test_eight_workers_and_restart(self):
        with TemporaryDirectory() as tmp:
            dbpath = Path(tmp)/"local.db"
            barrier = Barrier(8)

            def arrive(i):
                db = sqlite3.connect(dbpath, timeout=10)
                try:
                    barrier.wait(timeout=10)
                    return tool.record(db,*self.inputs,listing_signature=self.sig if i%2 else None)
                finally:
                    db.close()

            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(arrive, range(8)))
            self.assertTrue(all(r["state"] == "observed" for r in results))
            self.assertEqual(sum(r["new_observations"] for r in results),1)
            db = sqlite3.connect(dbpath)
            try:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM ag_full_claim_v1").fetchone()[0],1)
                late = tool.record(db,*self.inputs)
                self.assertEqual(late["new_observations"],0)
                self.assertTrue(late["ever_matched_listing"])
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
