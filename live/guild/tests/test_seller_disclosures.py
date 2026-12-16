"""Public disclosures only. All test transfers are synthetic and stay local."""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

from app import main, settledactivity, x402
from app.artifacts import agentguild_test_payers as bundled
from tests.test_mcp_x402 import _call
from tests.test_settled_product_activity import report, store
from tests.test_watchlist_evidence import buyer
from tests.test_watchlist_progression import activity, receipt, START, SIGNED, LATER

SDK = Path(__file__).resolve().parents[3] / "sdk" / "agentguild_test_payers.py"
spec = importlib.util.spec_from_file_location("local_seller", SDK)
local = importlib.util.module_from_spec(spec)
spec.loader.exec_module(local)

PATH = "/x402/test-payers"
TOOL = "guild_x402_test_payers"
PAYAPI = "0x171d8021b98c53DCbB3c9C30CBbBeb1b01850fCA"
SCOUT = "0x54e163e9b8edda194d83f46add921bfa5fc5f4e0"
REVIEWER = "0x7722DfAE6bbed2Fd02Dc07455c2f5BF14bE25E4a"
SELLER = "0x" + "ef" * 20
UNLISTED = "0x" + "dc" * 20


def make(n=1, **overrides):
    event = dict(network=local.NETWORK, asset=local.ASSET, transaction="0x" + format(n, "064x"),
                 log_index=12, payer=PAYAPI, pay_to=SELLER, amount_atomic="5000")
    return {**event, **overrides}


def summary(rows, refs=()):
    return local.summarize(rows, expected_payee=SELLER, test_receipts=refs)


def test_local_ledger_conserves_total_and_minimises_returned_information():
    a = make()
    b = make(log_index=13, payer=SCOUT, amount_atomic="10000")
    c = make(3, payer=UNLISTED)
    rows = [a, b, c, make(payer=PAYAPI.lower())]
    saved = copy.deepcopy(rows)
    for order in (rows, rows[::-1]):
        working = summary(order, [a, a])
        assert working["gross"] == {"transfers": 3, "amount_atomic": "20000"}
        assert working["duplicate_copies_ignored"] == 1
        assert working["groups"] == {
            "caller_documented_test": {"transfers": 1, "amount_atomic": "5000"},
            "sender_match_only": {"transfers": 1, "amount_atomic": "10000"},
            "unknown": {"transfers": 1, "amount_atomic": "5000"},
        }
        assert all(v.lower() not in json.dumps(working).lower() for v in
                   [PAYAPI, SELLER, SCOUT, UNLISTED, a["transaction"], c["transaction"]])
        assert working["customers_established"] is None
        assert working["receipts_authenticated_by_this_check"] is False
        assert working["authorizes_replay"] is working["authorizes_payment"] is False
    assert rows == saved
    assert summary(rows)["groups"]["sender_match_only"]["transfers"] == 2
    assert summary(rows)["groups"]["caller_documented_test"]["transfers"] == 0
    assert summary(rows, [c])["groups"]["unknown"]["transfers"] == 0
    assert summary([])["gross"] == {"transfers": 0, "amount_atomic": "0"}


@pytest.mark.parametrize("bad", [
    {"network": "eip155:1"}, {"asset": UNLISTED}, {"pay_to": SCOUT}, {"payer": SELLER},
    {"payer": "0x" + "0" * 40}, {"payer": 1}, {"payer": SCOUT + "\n"},
    {"payer": "0x" + "aa" * 19}, {"signature": "private"}, {"arbitrary": False},
    {"log_index": True}, {"log_index": -1}, {"log_index": 1.0}, {"log_index": 2**64},
    {"transaction": "0x" + "0" * 64}, {"transaction": "0x" + "a" * 63},
    {"amount_atomic": "1.5"}, {"amount_atomic": "01"}, {"amount_atomic": "0"},
    {"amount_atomic": "-1"}, {"amount_atomic": 5000}, {"amount_atomic": str(2**256)},
])
def test_bad_rows_and_proof_copies_are_rejected_in_full(bad):
    for entries, refs in (([make(), make(2, **bad)], []), ([make()], [make(**bad)])):
        with pytest.raises(ValueError):
            summary(entries, refs)


@pytest.mark.parametrize("drift", [dict(amount_atomic="5001"), dict(payer=SCOUT),
                                  dict(transaction="0x" + "c1"*32), dict(log_index=13)])
def test_test_references_require_the_exact_supplied_event(drift):
    a, b = make(), make(**drift)
    with pytest.raises(ValueError):
        summary([a], [b])
    if set(drift) & {"amount_atomic", "payer"}:
        with pytest.raises(ValueError):
            summary([a, b])
        with pytest.raises(ValueError):
            summary([b, a])
        with pytest.raises(ValueError):
            summary([a], [a, b])


def test_bounded_integer_only_accounting_and_copies():
    val = 2**256 - 1
    rows = [make(i, amount_atomic=str(val)) for i in range(1, local.MAX_EVENTS + 1)]
    assert summary(rows)["gross"]["amount_atomic"] == str(val * len(rows))
    with pytest.raises(ValueError):
        summary(rows + rows[:1])
    with pytest.raises(ValueError):
        summary([], rows + rows[:1])
    for obj in (None, (x for x in rows), [None], [{}], {"items": rows}, [make(), []]):
        with pytest.raises(ValueError):
            summary(obj)
    a = local.declarations()
    b = local.roles()
    assert len(a["payers"]) == len(b) == 9
    assert b[local.NETWORK, PAYAPI.lower()] == "payapi_canary"
    assert b == settledactivity._DECLARED_TESTS == bundled.roles()
    a["payers"][0].clear()
    b.clear()
    assert local.declarations() == bundled.declarations() and local.roles() != b


def test_directory_free_and_identical_over_http_mcp_and_local(buyer, monkeypatch):
    client, db, fac = buyer

    def forbidden(*args, **kwargs):
        raise AssertionError("free directory made a payment call")

    monkeypatch.setattr(x402, "_facilitator", forbidden)
    monkeypatch.setattr(main, "meter", forbidden)
    guide = client.get("/.well-known/agent-guild.json").json()["seller_test_payers"]
    assert guide["mcp"] == TOOL and guide["method"] == "GET" and guide["path"] == PATH
    assert not guide["arguments"] and guide["cost_credits"] == 0
    first = client.get(PATH)
    assert first.status_code == 200 and "payment-required" not in first.headers
    assert "max-age=300" in first.headers["cache-control"]
    doc = first.json()
    assert doc == local.declarations() == _call(TOOL, {}).structured_content
    assert doc["as_of"] == guide["as_of"] and doc["cost_credits"] == 0
    assert doc["authorizes_payment"] is doc["authorizes_replay"] is doc["establishes_safety"] is False
    assert len({i["source"] for i in doc["payers"]}) == 7
    assert guide["local_python"] == doc["local_python"] == "/sdk/agentguild_test_payers.py"
    assert SDK.read_bytes() == client.get(doc["local_python"]).content
    assert PATH in client.get("/llms.txt").text
    for key in ("X-Payment", "Authorization", "X-API-Key", "Payment-Signature"):
        resp = client.get(PATH, headers={key: "discard-example"})
        assert resp.status_code == 422 and "discard-example" not in resp.text
    assert client.get(PATH + "?payer=test").status_code == 422
    assert client.request("GET", PATH, content=b"{}").status_code == 422
    assert client.post(PATH, json={"payer": "test"}).status_code == 405
    assert not db.billing_log


def test_reviewer_is_a_sender_match_only_even_after_repeat_purchases(store):
    assert [i for i in local.declarations()["payers"] if i["address"] == REVIEWER.lower()] == [
        {"publisher": "lumi_trades", "role": "reviewer", "address": REVIEWER.lower(),
         "source": "https://lumitrades.io/.well-known/agent-registration.json"}]
    first, second = make(1, payer=REVIEWER), make(2, payer=REVIEWER.lower())
    rows = [first, second, second]
    counts = summary(rows)
    assert counts["gross"] == counts["groups"]["sender_match_only"] == {
        "transfers": 2, "amount_atomic": "10000"}
    assert counts["groups"]["caller_documented_test"]["transfers"] == 0
    one = summary(rows, [second])
    assert one["groups"]["sender_match_only"] == one["groups"]["caller_documented_test"] == {
        "transfers": 1, "amount_atomic": "5000"}
    receipt(store, 1, payer=REVIEWER, at=START)
    receipt(store, 2, payer=REVIEWER.lower(), at=LATER)
    receipt(store, 3, payer=REVIEWER, at=LATER, network="eip155:1")
    before = copy.deepcopy(store.billing_log)
    raw = report(store)
    assert raw["by_product"]["watchlist"]["transactions"] == 3
    assert raw["demand_estimate"]["excluded"] == {
        "lumi_trades": {"transactions": 2, "revenue_usd": 0.01}}
    assert raw["demand_estimate"]["transactions"] == 1
    assert activity(store)["excluding_declared_tests"]["offered_wallets"] == 1
    assert REVIEWER.lower() not in json.dumps([counts, one, raw]).lower()
    assert store.billing_log == before


def test_review_receipt_is_scoped_to_one_event():
    wallet = "0x4C29Ec4F680CA88d0019edBfe3A8FF5c80499494"
    row, = [r for r in local.declarations()["payers"] if r["publisher"] == "use_tested"]
    assert row == {"address": wallet.lower(), "publisher": "use_tested", "role": "reviewer",
                   "source": "https://usetested.com/v1/review?service=random.openverbs.com"}
    paid = make(7, payer=wallet)
    another = dict(paid, log_index=13)
    before = summary([paid, another])
    assert before["groups"]["sender_match_only"]["transfers"] == 2
    after = summary([paid, another, paid], [dict(paid, payer=wallet.lower())])
    assert after["gross"] == before["gross"] == {"transfers": 2, "amount_atomic": "10000"}
    assert after["groups"]["caller_documented_test"]["transfers"] == 1
    assert after["groups"]["sender_match_only"]["transfers"] == 1
    assert after["receipts_authenticated_by_this_check"] is False


def test_public_review_sender_changes_only_demand_estimate(store):
    wallet, = [a for (_, a), source in local.roles().items() if source == "use_tested"]
    receipt(store, 1, payer=wallet, at=START)
    receipt(store, 2, payer=wallet, at=LATER, network="eip155:1")
    receipt(store, 3, payer=UNLISTED, at=LATER)
    before = copy.deepcopy(store.billing_log)
    raw = report(store)
    assert raw["by_product"]["watchlist"]["transactions"] == 3
    assert raw["demand_estimate"]["transactions"] == 2
    assert raw["demand_estimate"]["excluded"] == {
        "use_tested": {"transactions": 1, "revenue_usd": 0.005}}
    assert wallet not in json.dumps(raw).lower()
    assert store.billing_log == before


def test_test_payers_do_not_change_ledger_or_exclude_other_networks(store):
    for i, wallet in enumerate((PAYAPI, *[a for (n, a), name in local.roles().items() if name == "vet402"]), 1):
        receipt(store, i, payer=wallet, at=START)
        receipt(store, i + 5, SIGNED, payer=wallet.upper(), at=LATER, amount_atomic="50000")
    receipt(store, 21, payer=PAYAPI.lower(), at=START, network="eip155:1")
    receipt(store, 22, payer=UNLISTED, at=START)
    before = copy.deepcopy(store.billing_log)
    raw = report(store)
    assert raw["by_product"]["watchlist"]["transactions"] == 5
    assert raw["by_product"]["signed_watchlist"]["transactions"] == 3
    clean = raw["demand_estimate"]
    assert clean["transactions"] == 2
    assert clean["excluded"] == {"payapi_canary": {"transactions": 2, "revenue_usd": 0.055},
                                 "vet402": {"transactions": 4, "revenue_usd": 0.11}}
    assert clean["revenue_usd"] == 0.01 and clean["distinct_wallets"] == 2
    counts = activity(store)
    assert counts["offered_wallets"] == 5
    assert counts["excluding_declared_tests"]["offered_wallets"] == 2
    assert counts["excluding_declared_tests"]["wallets_with_later_matching_purchase"] == 0
    assert PAYAPI.lower() not in json.dumps([counts, raw]).lower()
    assert store.billing_log == before
