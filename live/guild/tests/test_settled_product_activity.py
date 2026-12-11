"""Product evidence must come from the ledger, never the half-cent price."""
import copy
import json

import pytest

from app import experiments, payments, x402
from app.store import Store


WALLET = "0x" + "ef" * 20
OTHER = "0x" + "dc" * 20


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("GUILD_X402_FIRST_PARTY_PAYERS", raising=False)
    monkeypatch.setenv("GUILD_PUBLIC_HOST", "https://guild.example/")
    return Store(path=str(tmp_path / "guild.json"))


def receipt(store, number, request=None, **overrides):
    request = request or payments.flags_request()
    record = {
        "type": "x402_payment", "endpoint": request.operation,
        "resource": request.resource_url, "network": "eip155:8453",
        "payer": WALLET, "amount_atomic": "5000",
        "transaction": "0x" + format(number, "064x"),
        "mainnet": True, "confirmed": True, "status": "settled_confirmed",
        "at": "2026-11-10T00:00:01Z",
    }
    record.update(overrides)
    store.billing_log.append(record)
    return record


def report(store):
    return store.escrow_summary()["real_settlement"]["settled_product_activity"]


def test_gateway_records_allow_exact_splits_and_never_expose_buyers(store):
    for n, request in enumerate([
        payments.flags_request(0.65), payments.agent_flags_request("agent_private"),
        payments.reputation_request("agent_private"), payments.journey_request("agent_private"),
        payments.evidence_request("agent_private"), payments.search_request("private-query"),
        payments.check_request("private-query"), payments.check_request("private-query", signed=True),
    ], start=1):
        store.record_x402_payment(request.operation, request.cost, {
            "resource": request.resource_url, "network": "eip155:8453",
            "amount_atomic": str(request.cost * 1000), "payer": WALLET,
            "transaction": "0x" + format(n, "064x"), "mainnet": True,
            "status": "settled_confirmed", "confirmed": True,
        })
    before = copy.deepcopy(store.billing_log)
    result = report(store)
    products = result["by_product"]
    assert {name for name, row in products.items() if row["transactions"]} == {
        "watchlist", "agent_flags", "reputation", "journey", "evidence",
        "search", "check", "signed_decision"}
    assert all(row["repeat_wallets"] == 0 for row in products.values())
    assert products["watchlist"]["revenue_usd"] == 0.005
    assert products["signed_decision"]["revenue_usd"] == 1
    assert sum(row["revenue_usd"] for row in products.values()) == pytest.approx(
        store.settled_revenue_headline()["external_settled_revenue_usd"])
    assert store.billing_log == before
    for value in (WALLET, "private-query", "agent_private", x402.public_host(),
                  "min_suspicion", "0x" + format(1, "064x")):
        assert value not in json.dumps(result)


def test_only_repeat_within_same_product_network_and_real_utc_day(store):
    receipt(store, 1)
    receipt(store, 2, payer=WALLET.upper(), at="2026-11-11T00:30:00+01:00")
    receipt(store, 3, payer=OTHER)
    receipt(store, 4, payer=OTHER, at="2026-11-11T00:00:01Z")
    receipt(store, 1, network="eip155:1")
    receipt(store, 5, payer="")
    receipt(store, 6, payer=WALLET, at="2026-11-12T00:00:00")
    receipt(store, 7, payer=WALLET, at="missing")
    receipt(store, 8, payments.agent_flags_request("agent_abc"))
    assert report(store)["by_product"]["watchlist"] == {
        "transactions": 8, "revenue_usd": 0.04, "distinct_wallets": 3,
        "repeat_wallets": 2, "repeat_transactions_after_first": 4,
        "wallets_on_multiple_utc_days": 1, "transactions_without_wallet": 1}
    assert report(store)["by_product"]["agent_flags"]["repeat_wallets"] == 0


def test_signed_watchlist_is_distinct_at_any_price(store):
    receipt(store, 1)
    receipt(store, 2, endpoint="signed_watchlist",
            resource=x402.public_host() + "/flags/evidence?min_suspicion=0.4")
    receipt(store, 3, endpoint="signed_watchlist", amount_atomic="250000",
            resource=x402.public_host() + "/flags/evidence?min_suspicion=0.5")
    products = report(store)["by_product"]
    assert products["signed_watchlist"]["repeat_wallets"] == 1
    assert products["signed_watchlist"]["revenue_usd"] == 0.255
    assert products["watchlist"]["transactions"] == 1


def test_inexact_or_unknown_operation_never_inferred_from_price_or_url(store):
    for n, resource in enumerate([
        None, "https://other.example/flags", x402.public_host() + "/flags/extra",
        x402.public_host() + "/search?x=/flags", x402.public_host() + "/flags#other",
        x402.public_host() + "/agents/a/b/flags", {"url": "/flags"},
    ]):
        receipt(store, n, resource=resource)
    receipt(store, 8, endpoint="untrusted-label")
    receipt(store, 9, endpoint=None)
    receipt(store, 10, endpoint="best_agent", resource=None)
    products = report(store)["by_product"]
    assert products["fraud_check_unspecified"]["transactions"] == 7
    assert products["best_agent_unspecified"]["transactions"] == 1
    assert products["unknown"]["transactions"] == 2
    assert products["watchlist"]["transactions"] == products["agent_flags"]["transactions"] == 0
    assert "untrusted-label" not in json.dumps(products)


def test_exclusions_deduplication_and_conflicts_are_global_before_grouping(store, monkeypatch):
    monkeypatch.setenv("GUILD_X402_FIRST_PARTY_PAYERS", OTHER)
    receipt(store, 1, payer=OTHER)
    receipt(store, 2, first_party_payer=True)
    receipt(store, 3, confirmed=False)
    receipt(store, 4, mainnet=False)
    receipt(store, 5, status="settled_unconfirmed")
    receipt(store, 6, transaction="malformed")
    receipt(store, 7)
    receipt(store, 7, first_party_payer=True)
    receipt(store, 8)
    receipt(store, 8, payments.agent_flags_request("agent_abc"))
    receipt(store, 9)
    receipt(store, 9, amount_atomic="9000")
    first = receipt(store, 10)
    receipt(store, 10, transaction=first["transaction"].upper(), payer=WALLET.upper())
    result = report(store)
    assert result["invalid_transaction_records_excluded"] == 1
    assert result["conflicting_transactions_excluded"] == 3
    assert result["duplicate_records_ignored"] == 1
    assert result["by_product"]["watchlist"]["revenue_usd"] == 0.005
    assert result["by_product"]["watchlist"]["repeat_wallets"] == 0
    assert result["by_product"]["agent_flags"]["transactions"] == 0
    assert "settled_product_activity" not in experiments.commercial_metrics(
        store, operation="best_agent")


def test_new_version_returns_require_two_days_and_a_new_version(store):
    first = payments.signed_watchlist_request("we1_" + "a" * 64)
    second = payments.signed_watchlist_request("we1_" + "b" * 64)
    field = "wallets_buying_different_signed_versions_on_different_utc_days"
    receipt(store, 1, first)
    receipt(store, 2, second)
    receipt(store, 3, first, payer=OTHER)
    receipt(store, 4, first, payer=OTHER, at="2026-11-11T00:00:00Z")
    assert report(store)[field] == 0
    receipt(store, 5, second, at="2026-11-11T00:00:00Z")
    assert report(store)[field] == 1
    assert experiments.commercial_metrics(store)["settled_product_activity"] == report(store)
