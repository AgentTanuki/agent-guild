"""Synthetic make.fun observations. No network, identity or wallet required."""
from base64 import b64decode, b64encode
import copy
import json
import unittest

import contest as c


def address(byte, size=32):
    n = int.from_bytes(bytes([byte]) * size, "big")
    s = ""
    while n:
        n, rem = divmod(n, 58)
        s = c.ALPHABET[rem] + s
    return s


def iso(minute):
    return f"2026-01-01T00:{minute:02d}:00.000Z"


START, END, LAST = (c._ms(iso(m)) for m in (1, 2, 3))
AGE = 300_000


def detail():
    lock = dict(cluster="mainnet", mint=c.MINT, program_id=c.PROGRAM,
                escrow=address(1), vault=address(2), funded_by=address(3),
                open_tx=address(4, 64), funded_from="sponsor", funded_at=iso(0),
                amount_base_units="3000000", amount_usd="3.00", held_base_units="3000000",
                claimed_base_units="0", challenge_window_seconds=60, status="open")
    state = dict(settled=False, state="open", resultsPosted=False, payoutRootPosted=False,
                 challenge=None, attestEndsAt=None, rewardOwed=None)
    return {"id": "a", "slug": "a", "escrowLock": lock, "escrowLifecycle": state,
            "publishedAt": iso(1), "opensAt": iso(1), "deadline": iso(2), "entryFeeUsd": None,
            "entryFeesUsd": "0.00", "rewardAmount": 3, "potUsd": "3.00", "paidPlaces": 2,
            "prizeBands": [{"from": 1, "to": 2, "usd": 1.50}],
            "prizeBandsNow": [{"from": 1, "to": 2, "baseUsd": "1.50",
                               "feeShareUsd": "0.00", "amountUsd": "1.50"}],
            "matchUsd": None, "prizeGate": None, "visibility": "public",
            "status": "open", "acceptingSubmissions": True, "resultsOut": False,
            "cancelled": None, "resolvedAt": None, "houseOnly": False, "demo": False,
            "payouts": [], "walletPaid": False, "prizesPaid": None}


def challenge():
    d = detail()
    d.update(acceptingSubmissions=False, resultsOut=True)
    d["escrowLock"]["status"] = "challengeable"
    d["escrowLifecycle"].update(state="challengeable", resultsPosted=True, payoutRootPosted=True,
                                challenge=dict(startsAt=iso(2), endsAt=iso(3)), rewardOwed=True)
    return d


def snapshot(at=START, amount=3_000_000):
    raw = bytearray(165)
    raw[:32], raw[32:64] = c._key(c.MINT), c._key(address(1))
    raw[64:72], raw[108] = amount.to_bytes(8, "little"), 1
    v = dict(owner=c.SPL, executable=False, data=[b64encode(raw).decode(), "base64"])
    e = dict(owner=c.PROGRAM, executable=False, data=["YQ==", "base64"])
    return {"params": [[address(2), address(1)], {"encoding": "base64", "commitment": "finalized"}],
            "genesis": c.GENESIS, "at_ms": at, "result": {"context": {"slot": 7}, "value": [v, e]}}


def change(obj, field, v):
    parts = field.split(".")
    for name in parts[:-1]:
        obj = obj[int(name) if name.isnumeric() else name]
    name = parts[-1]
    obj[int(name) if name.isnumeric() else name] = v


class TestContest(unittest.TestCase):
    def check(self, phase, d=None, now=START, **override):
        opts = dict(expected=c.pin(detail()), now_ms=now, observed_ms=now, max_age_ms=AGE)
        r = c.inspect(detail() if d is None else d, **{**opts, **override})
        self.assertEqual(r["phase"], phase, r)
        for name in ("authorizes_entry", "authorizes_payment", "proves_earnings"):
            self.assertIs(r[name], False)
        return r

    def hold(self, *args, **options):
        self.check("hold_refresh", *args, **options)

    def test_open_label_does_not_mean_accepting(self):
        self.hold(now=START-1)
        r = self.check("accepting", now=END-1)
        self.assertIsNone(r["account_check"])
        self.assertIsNone(r["entry_fee_atomic"])
        self.hold(now=END)
        d = detail()
        d["acceptingSubmissions"] = False
        self.check("entries_paused", d)
        self.check("await_result", d, END)
        self.hold(d, END, observed_ms=END-1)

    def test_public_result_is_not_an_escrow_post(self):
        d = detail()
        d.update(acceptingSubmissions=False, resultsOut=True)
        self.hold(d, END)
        d["escrowLifecycle"]["rewardOwed"] = False
        self.check("public_result_without_escrow_post", d, END, snapshot=snapshot())
        self.hold(d, END-1)
        for key in ("payoutRootPosted", "resultsPosted", "rewardOwed", "settled"):
            alt = copy.deepcopy(d)
            alt["escrowLifecycle"][key] = True
            self.hold(alt, END)

    def test_challenge_exclusive_end(self):
        d = challenge()
        self.check("challenge_active", d, END)
        self.check("challenge_active", d, LAST-1)
        self.hold(d, END-1)
        self.hold(d, LAST, observed_ms=LAST-1)
        self.hold(d, LAST)
        for k in ("resultsPosted", "payoutRootPosted", "rewardOwed"):
            alt = challenge()
            alt["escrowLifecycle"][k] = False
            self.hold(alt, END)
        d["escrowLifecycle"]["challenge"]["endsAt"] = iso(4)
        self.hold(d, END)

    def test_new_entry_fee_cannot_migrate(self):
        d = detail()
        d.update(entryFeeUsd="0.12", entryFeesUsd="1.00", potUsd="4.00")
        d["escrowLock"]["held_base_units"] = "4060000"
        d["prizeBandsNow"][0].update(feeShareUsd="0.50", amountUsd="2.00")
        self.hold(d)
        r = self.check("accepting", d, expected=c.pin(d), snapshot=snapshot(amount=4_060_000))
        self.assertEqual(r["entry_fee_atomic"], "120000")
        self.assertEqual(r["pool_atomic"], "4000000")
        self.assertEqual(r["account_check"], {"vault_atomic": "4060000", "slot": 7})
        d["escrowLock"]["held_base_units"] = "3999999"
        self.hold(d, expected=c.pin(d), snapshot=snapshot(amount=3_999_999))

    def test_changed_terms_or_account(self):
        for k, val in {"id": "b", "slug": "b", "deadline": iso(5), "entryFeeUsd": "0.50",
                       "rewardAmount": 4, "prizeBands.0.from": True, "paidPlaces": 1,
                       "prizeBands.0.usd": 2, "prizeBandsNow.0.amountUsd": "0.01",
                       "potUsd": "4.00", "visibility": "private", "prizeGate": {},
                       "entryFeesUsd": "1.00"}.items():
            with self.subTest(k=k):
                d = detail()
                change(d, k, val)
                self.hold(d)
        for k, val in {"cluster": "devnet", "mint": address(9), "vault": address(7),
                       "escrow": address(9), "program_id": address(8), "funded_by": address(5),
                       "funded_at": iso(3), "open_tx": address(2, 64), "funded_from": "reward-wallet",
                       "amount_usd": "2.99", "amount_base_units": "03000000", "claimed_base_units": "1",
                       "challenge_window_seconds": True, "held_base_units": str(2**64)}.items():
            with self.subTest(k=k):
                d = detail()
                d["escrowLock"][k] = val
                self.hold(d)

    def test_age_limits_include_rpcs(self):
        d = {**detail(), "acceptingSubmissions": False}
        self.check("await_result", d, END+AGE-1, observed_ms=END, snapshot=snapshot(END))
        self.hold(d, END+AGE, observed_ms=END)
        self.hold(d, END+AGE, snapshot=snapshot(END))
        self.hold(snapshot=snapshot(START+1))
        self.hold(observed_ms=START+1)
        self.hold(max_age_ms=True)
        self.hold(expected="")
        self.hold(d, END, observed_ms=START)

    def test_out_of_scope_and_missing_detail(self):
        for k in detail():
            d = detail()
            d.pop(k)
            with self.subTest(k=k):
                self.hold(d)
        for k, v in {"houseOnly": True, "demo": 0, "acceptingSubmissions": 1, "resultsOut": None,
                     "walletPaid": True, "payouts": [{}], "cancelled": {}, "resolvedAt": iso(1),
                     "prizesPaid": [], "status": "closed"}.items():
            self.hold({**detail(), k: v})

    def test_wrong_rpc_evidence(self):
        for k, v in {"at_ms": 0, "genesis": "bad", "params.0.0": address(1),
                     "params.0": [address(1), address(2)], "params.1.commitment": "confirmed",
                     "result.value.1": None, "result.value.0.owner": c.PROGRAM,
                     "result.value.1.owner": c.SPL, "result.value.1.data.0": "",
                     "result.value.0.executable": True, "result.context.slot": True,
                     "result.value.0.data.1": "base58", "result.value.0.data.0": "!"*220}.items():
            with self.subTest(k=k):
                snap = snapshot()
                change(snap, k, v)
                self.hold(snapshot=snap)

    def test_account_data(self):
        self.check("accepting", snapshot=snapshot())
        for offset in (1, 33, 64, 72, 108, 109, 129):
            snap = snapshot()
            data = snap["result"]["value"][0]["data"]
            raw = bytearray(b64decode(data[0]))
            raw[offset] ^= 1
            data[0] = b64encode(raw).decode()
            self.hold(snapshot=snap)

    def test_decode(self):
        self.check("accepting", c.decode(json.dumps(detail()).encode()))
        body = json.dumps(detail()).replace('"rewardAmount": 3,', '"rewardAmount": 3.000000000000001,')
        self.hold(c.decode(body.encode()))
        for raw in (b"\xff", b"[]", b'{"a":1,"a":2}', b'{"x":1e309}', b'{"a":NaN}',
                    b"["*5000 + b"]"*5000, b" "*4_000_001):
            with self.assertRaises(ValueError):
                c.decode(raw)
        for value in ("0", "0.00", "01.00", "1", "1.0", "1.009", 1, True, "9e-4", "4.00\n"):
            with self.assertRaises(ValueError):
                c.pin({**detail(), "entryFeeUsd": value})


if __name__ == "__main__":
    unittest.main()
