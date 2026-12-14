"""Only uniquely timed, exact receipts can show list-to-pack ordering."""
import copy
import json

import pytest

from app import experiments, payments, x402
from app.store import Store
from tests.test_settled_product_activity import OTHER, WALLET, receipt as _receipt, report, store


VERSION = "we1_" + "ab" * 32
SIGNED = payments.signed_watchlist_request(VERSION)
START = "2026-12-01T10:00:00Z"
LATER = "2026-12-01T10:01:00Z"


def mark_offer(db, row, version=VERSION, **overrides):
    facts = dict(settlement_network=row["network"], settlement_tx=row["transaction"],
                 settlement_confirmed=True, settlement_mainnet=True, settlement_mode="x402",
                 offered_signed_version=version, at=row["at"])
    db.record_event(None, "watchlist_snapshot", **{**facts, **overrides})


def receipt(db, n, request=None, **fields):
    row = _receipt(db, n, request, **fields)
    if request is None:
        mark_offer(db, row)
    return row


def activity(db):
    return experiments.commercial_metrics(db)["watchlist_offer_activity"]


def counts(db):
    result = activity(db)
    return (result["offered_wallets"], result["wallets_with_later_matching_purchase"],
            result["wallets_with_later_matching_purchase_within_7_days"])


def test_gateway_receipts_survive_reload_without_exposing_wallets(store, monkeypatch):
    for n, (request, at) in enumerate([(payments.flags_request(), START), (SIGNED, LATER)], 1):
        monkeypatch.setattr("app.store._now", lambda: at)
        store.record_x402_payment(request.operation, request.cost, {
            "resource": request.resource_url, "network": "eip155:8453",
            "amount_atomic": str(request.cost * 1000), "payer": WALLET,
            "transaction": "0x" + format(n, "064x"), "mainnet": True,
            "status": "settled_confirmed", "confirmed": True,
        })
    mark_offer(store, next(r for r in store.billing_log if r.get("endpoint") == "fraud_check"))
    db = Store(path=store.path)
    before = copy.deepcopy(db.billing_log)
    assert counts(db) == (1, 1, 1)
    public = experiments.commercial_metrics(db)["settled_product_activity"]
    assert public == report(db)
    for value in (WALLET, VERSION, START, LATER, x402.public_host(), "0x" + format(1, "064x")):
        assert value not in json.dumps(public)
        assert value not in json.dumps(activity(db))
    assert db.billing_log == before


@pytest.mark.parametrize("when, later, week", [
    ("2026-12-01T10:00:01+01:00", 0, 0),    # before in UTC
    ("2026-12-01T11:00:00+01:00", 0, 0),    # same instant
    ("2026-12-01T10:00:00.000001Z", 1, 1),
    ("2026-12-08T11:00:00+01:00", 1, 1),    # exactly 168 hours
    ("2026-12-08T10:00:00.000001Z", 1, 0),
    ("2026-12-02T10:00:00", 0, 0),          # timezone missing
    ("unknown", 0, 0),
    (None, 0, 0),
])
def test_strict_order_and_inclusive_week_independent_of_ledger_order(store, when, later, week):
    receipt(store, 2, SIGNED, at=when, payer=WALLET.upper(), amount_atomic="31000")
    receipt(store, 1, at=START, amount_atomic="1000")
    assert counts(store) == (1, later, week)
    assert report(store)["by_product"]["signed_watchlist"]["revenue_usd"] == 0.031


def test_any_pair_counts_once_and_networks_are_separate(store):
    assert counts(store) == (0, 0, 0)
    receipt(store, 1, at="2026-10-01T00:00:00Z")
    receipt(store, 2, SIGNED, at=LATER)
    receipt(store, 3, at=START)
    receipt(store, 4, at=LATER)  # tie cannot obscure an earlier qualifying receipt
    receipt(store, 5, SIGNED, at=LATER)
    receipt(store, 6, SIGNED, at="2026-12-30T00:00:00Z")
    receipt(store, 7, at=START, payer=OTHER)
    receipt(store, 8, SIGNED, at=LATER, payer=OTHER, network="eip155:1")
    assert counts(store) == (2, 1, 1)
    receipt(store, 7, at=START, payer=OTHER, network="eip155:1")
    assert counts(store) == (3, 2, 2)


def test_only_unambiguous_default_list_receipts_are_eligible(store, monkeypatch):
    monkeypatch.setenv("GUILD_X402_FIRST_PARTY_PAYERS", OTHER)
    receipt(store, 1, SIGNED, at=LATER)
    basic = payments.flags_request().resource_url
    for n, fields in enumerate([
        {"at": None}, {"at": "2026-12-01T00:00:00"}, {"payer": None},
        {"payer": "unknown"}, {"payer": OTHER}, {"transaction": "invalid"},
        {"confirmed": False}, {"mainnet": False}, {"status": "settled_unconfirmed"},
        {"resource": basic + "&extra=1"}, {"resource": basic + "0"},
        {"resource": "https://other.example/flags?min_suspicion=0.4"},
        {"resource": x402.public_host() + "/flags"}, {"endpoint": "signed_watchlist"},
    ], 2):
        receipt(store, n, **fields)
    receipt(store, 20, payments.flags_request(0.65))
    receipt(store, 21, payments.agent_flags_request("subject"))
    for n, conflict in enumerate([
        {"at": LATER}, {"resource": basic + "1"}, {"first_party_payer": True},
        {"payer": None}, {"amount_atomic": "3000"},
    ], 22):
        receipt(store, n, at=START)
        receipt(store, n, **{"at": START, **conflict})
    assert counts(store) == (0, 0, 0)


def test_ambiguous_signed_receipts_do_not_affect_existing_product_counts(store):
    receipt(store, 1, at=START)
    receipt(store, 1, at="2026-12-01T11:00:00+01:00")  # equivalent copy
    url = SIGNED.resource_url
    for n, resource in enumerate([url + "&extra=1", url + "#", url[:-1],
                                  url.replace(VERSION, VERSION.upper()), None], 2):
        receipt(store, n, SIGNED, at=LATER, resource=resource)
    receipt(store, 7, SIGNED, at=LATER)
    receipt(store, 7, SIGNED, at="2026-12-01T10:02:00Z")
    receipt(store, 8, SIGNED, at=LATER)
    receipt(store, 8, payments.signed_watchlist_request("we1_" + "f" * 64), at=LATER)
    receipt(store, 9, SIGNED, at=LATER, payer=None)
    assert counts(store) == (1, 0, 0)
    result = report(store)
    assert result["by_product"]["signed_watchlist"]["transactions"] == 8
    assert result["duplicate_records_ignored"] == 3
    receipt(store, 10, SIGNED, at=LATER)
    receipt(store, 10, SIGNED, at=LATER)
    assert counts(store) == (1, 1, 1)


def test_offer_event_must_match_both_transactions(store):
    original = _receipt(store, 1, at=START)
    receipt(store, 2, SIGNED, at=LATER)
    assert counts(store) == (0, 0, 0)  # historical sale without an offer
    mark_offer(store, original, version="we1_" + "cc" * 32)
    assert counts(store) == (1, 0, 0)
    mark_offer(store, original)
    assert counts(store) == (0, 0, 0)  # conflicting versions
    row = receipt(store, 3, at=START)
    mark_offer(store, row)
    assert counts(store) == (1, 1, 1)
    assert activity(store)["offered_transactions"] == 1


@pytest.mark.parametrize("changes", [
    {"settlement_mainnet": False}, {"settlement_confirmed": False},
    {"settlement_mode": "credits_sandbox"}, {"settlement_network": "eip155:1"},
    {"first_party_payer": True}, {"offered_signed_version": None},
    {"at": "2026-11-01T10:00:00Z"}, {"at": "missing"},
])
def test_invalid_offer_evidence_is_omitted(store, changes):
    row = _receipt(store, 1, at=START)
    mark_offer(store, row, **changes)
    receipt(store, 2, SIGNED, at=LATER)
    assert counts(store) == (0, 0, 0)


PROBE = "0xA19F621581DBc851a21D6179868111709a52aCCC"
SCOUT = "0x54E163e9B8eDDa194D83F46AdD921bfA5fc5f4E0"
TEST = "0x2b5586cA1E28b6310Ada60d03Cd432493bEA2C49"
SETTLED_SCOUT = "0xA1d1C0cf717402ff3651aA4873CcF96410B01978"


def test_exclude_declared_probes_after_dedup_only_in_demand_view(store):
    for n, wallet in enumerate((SCOUT, PROBE, TEST, WALLET, OTHER), 1):
        receipt(store, n, payer=wallet, at=START)
        if wallet != OTHER:
            receipt(store, n + 10, SIGNED, payer=wallet.lower(), at=LATER, amount_atomic="50000")
    receipt(store, 1, payer=SCOUT.upper(), at=START)
    receipt(store, 20, payer=SCOUT, at=START, network="eip155:1")
    receipt(store, 21, payer="", at=START)
    before = copy.deepcopy(store.billing_log)
    totals = report(store)
    assert totals["by_product"]["watchlist"]["transactions"] == 7
    d = totals["demand_estimate"]
    assert d["transactions"] == 4 and d["distinct_wallets"] == 3
    assert d["revenue_usd"] == 0.065
    assert d["by_product"]["signed_watchlist"]["transactions"] == 1
    assert d["excluded"] == {
        "probe402": {"transactions": 2, "revenue_usd": 0.055},
        "nohumans": {"transactions": 4, "revenue_usd": 0.11},
        "unusable_binding": {"transactions": 1, "revenue_usd": 0.005}}
    assert d["largest_wallet_transactions"] == 2
    assert d["without_unique_largest_wallet_by_count"] == {"transactions": 2, "revenue_usd": 0.01}
    assert activity(store)["offered_transactions"] == 6
    assert activity(store)["excluding_declared_tests"] == {
        "offered_transactions": 3, "offered_wallets": 3,
        "wallets_with_later_matching_purchase": 1,
        "wallets_with_later_matching_purchase_within_7_days": 1}
    assert store.billing_log == before
    assert all(addr.lower() not in json.dumps([d, activity(store)]).lower()
               for addr in [SCOUT, PROBE, TEST, OTHER, WALLET])


def test_scout_receipts_stay_in_totals_and_out_of_eligible_demand_on_base_only(store):
    # Three basic calls across dates, one duplicate, a synthetic upgrade,
    # the same address on a different chain and an unrelated paying wallet.
    for i, at in enumerate([START, LATER, "2026-12-02T14:02:00Z"], 100):
        receipt(store, i, payer=SETTLED_SCOUT, at=at)
    receipt(store, 100, payer=SETTLED_SCOUT.lower(), at=START)
    first = report(store)
    assert first["by_product"]["watchlist"]["transactions"] == 3
    demand = first["demand_estimate"]
    assert demand["transactions"] == demand["distinct_wallets"] == demand["revenue_usd"] == 0
    assert demand["excluded"] == {"settled_scout": {"transactions": 3, "revenue_usd": 0.015}}
    assert demand["without_unique_largest_wallet_by_count"] is None
    receipt(store, 103, SIGNED, payer=SETTLED_SCOUT.upper(), at=LATER, amount_atomic="50000")
    receipt(store, 104, payer=SETTLED_SCOUT, network="eip155:1", at=START)
    receipt(store, 105, payer=OTHER, at=START)
    before = copy.deepcopy(store.billing_log)
    all_products = report(store)
    assert all_products["by_product"]["watchlist"]["transactions"] == 5
    d = all_products["demand_estimate"]
    assert d["transactions"] == d["distinct_wallets"] == 2
    assert d["revenue_usd"] == 0.01 and d["by_product"]["signed_watchlist"]["transactions"] == 0
    assert d["excluded"] == {"settled_scout": {"transactions": 4, "revenue_usd": 0.065}}
    raw = activity(store)
    assert raw["offered_wallets"] == 3 and raw["wallets_with_later_matching_purchase"] == 1
    clean = raw["excluding_declared_tests"]
    assert clean["offered_wallets"] == clean["offered_transactions"] == 2
    assert clean["wallets_with_later_matching_purchase_within_7_days"] == 0
    assert SETTLED_SCOUT.lower() not in json.dumps([d, raw]).lower()
    assert store.billing_log == before


def test_no_arbitrary_leader_or_eligibility_from_conflicts(store):
    assert report(store)["demand_estimate"]["without_unique_largest_wallet_by_count"] is None
    receipt(store, 1, payer=SCOUT, at=START)
    receipt(store, 1, payer=OTHER, at=START)
    receipt(store, 2, payer=WALLET, at=START)
    receipt(store, 3, payer=OTHER, at=START, amount_atomic="10000")
    d = report(store)["demand_estimate"]
    assert d["transactions"] == 2 and d["excluded"] == {}
    assert d["largest_wallet_transactions"] == 1
    assert d["without_unique_largest_wallet_by_count"] is None
    assert activity(store)["excluding_declared_tests"]["offered_transactions"] == 2
