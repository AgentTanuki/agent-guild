"""Aggregate settlement evidence, distinct from agent identity and useful outcomes."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Iterable


def _transaction_key(record: dict[str, Any]) -> tuple[str, str] | None:
    network = str(record.get("network") or "").strip().lower()
    tx = str(record.get("transaction") or "").strip().lower()
    if (re.fullmatch(r"eip155:[1-9][0-9]*", network)
            and re.fullmatch(r"0x[0-9a-f]{64}", tx)):
        return network, tx
    return None


def _wallet(record: dict[str, Any]) -> str | None:
    payer = str(record.get("payer") or "").strip().lower()
    return payer if re.fullmatch(r"0x[0-9a-f]{40}", payer) else None


def wallet_transaction_activity(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate already-confirmed mainnet rows after first-party exclusion.

    This does not verify a new payment or change revenue recognition. Repeated
    copies of a transaction cannot invent another payment, and a conflicting
    payer binding cannot be assigned to either wallet. Unknown or unsupported
    bindings remain explicitly outside this EVM-only measure, not outside revenue.
    No wallet, transaction identifier or customer journal is returned.
    """
    bindings: dict[tuple[str, str], set[str]] = {}
    invalid = duplicates = 0
    for record in records:
        key, payer = _transaction_key(record), _wallet(record)
        if key is None or payer is None:
            invalid += 1
            continue
        payers = bindings.setdefault(key, set())
        if payer in payers:
            duplicates += 1
        payers.add(payer)

    wallet_counts: Counter[tuple[str, str]] = Counter()
    conflicts = 0
    for (network, _transaction), payers in bindings.items():
        if len(payers) != 1:
            conflicts += 1
            continue
        wallet_counts[(network, next(iter(payers)))] += 1
    repeated = [count for count in wallet_counts.values() if count > 1]
    return {
        "version": "settled-wallet-activity-v1",
        "scope": "global_confirmed_mainnet_x402_excluding_known_first_party",
        "source": "append_only_settlement_ledger",
        "wallet_unit": "(eip155 network, case-normalized payer address)",
        "wallets_with_confirmed_transactions": len(wallet_counts),
        "wallets_with_multiple_transactions": len(repeated),
        "distinct_transactions": sum(wallet_counts.values()),
        "transactions_from_repeat_wallets": sum(repeated),
        "repeat_transactions_after_first": sum(count - 1 for count in repeated),
        "excluded_records_missing_or_invalid_binding": invalid,
        "duplicate_records_ignored": duplicates,
        "conflicting_transactions_excluded": conflicts,
        "interpretation": (
            "Wallet transaction repetition is not a count of agents, independent "
            "owners, useful outcomes or retention across time periods. Caller "
            "identity and intent remain unknown unless separately evidenced. "
            "Known first-party settlements are excluded using the same rule as "
            "revenue; unknown ownership is retained. Duplicate transaction "
            "records and ambiguous payer bindings cannot create repetition. "
            "Only valid EVM network/address/transaction bindings are counted; "
            "excluded bindings do not erase confirmed revenue. This global "
            "measure cannot promote a scoped price or product experiment."),
    }


def _product(record: dict[str, Any], origin: str) -> str:
    """Use the gateway's operation and exact stored resource, never the price.

    No caller-supplied labels or resource substrings become output keys.
    Several operations charge two different routes under a common name.
    """
    op = record.get("endpoint")
    resource = record.get("resource")
    path = ""
    if (isinstance(resource, str) and origin and resource.startswith(origin + "/")
            and "#" not in resource):
        path = resource[len(origin):].partition("?")[0]
    if op == "fraud_check":
        if path == "/flags":
            return "watchlist"
        if re.fullmatch(r"/agents/[A-Za-z0-9_-]+/flags", path):
            return "agent_flags"
        return "fraud_check_unspecified"
    if op == "best_agent":
        return {"/search": "search", "/check": "check"}.get(
            path, "best_agent_unspecified")
    if op == "reputation":
        if re.fullmatch(r"/agents/[A-Za-z0-9_-]+/journey", path):
            return "journey"
        if re.fullmatch(r"/agents/[A-Za-z0-9_-]+/reputation", path):
            return "reputation"
        return "reputation_unspecified"
    if op in ("evidence", "risk_score", "machine_envelope", "payment_decision",
              "protected_payment_decision", "signed_decision", "deep_preflight",
              "evidence_bundle", "watch_cycle", "signed_watchlist"):
        return op
    return "unknown"


def _utc_instant(record: dict[str, Any]) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(record.get("at"))
        if stamp.tzinfo is not None:
            return stamp.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def _utc_day(record: dict[str, Any]) -> str | None:
    stamp = _utc_instant(record)
    return stamp.date().isoformat() if stamp else None


# Publicly declared test addresses, checked 2026-12-13 and 2026-12-14. Base only.
# These exclusions are for demand analysis, never for settlement or attribution.
# https://probe402.com/method and https://nohumans.directory/methodology
# https://settled.tools/data (the scout wallet, not the attestation signer)
_DECLARED_TESTS = {
    ("eip155:8453", "0xa19f621581dbc851a21d6179868111709a52accc"): "probe402",
    ("eip155:8453", "0x54e163e9b8edda194d83f46add921bfa5fc5f4e0"): "nohumans",
    ("eip155:8453", "0x2b5586ca1e28b6310ada60d03cd432493bea2c49"): "nohumans",
    ("eip155:8453", "0xa1d1c0cf717402ff3651aa4873ccf96410b01978"): "settled_scout",
}


def _product_counts(products):
    by_product = {}
    for product, receipts in sorted(products.items()):
        counts = Counter(wallet for wallet, _, _ in receipts if wallet is not None)
        days_by_wallet = defaultdict(set)
        for wallet, _, day in receipts:
            if wallet is not None and day is not None:
                days_by_wallet[wallet].add(day)
        by_product[product] = {
            "transactions": len(receipts),
            "revenue_usd": round(sum(amount for _, amount, _ in receipts) / 1e6, 6),
            "distinct_wallets": len(counts),
            "repeat_wallets": sum(n > 1 for n in counts.values()),
            "repeat_transactions_after_first": sum(n - 1 for n in counts.values()),
            "wallets_on_multiple_utc_days": sum(
                len(days) > 1 for days in days_by_wallet.values()),
            "transactions_without_wallet": len(receipts) - sum(counts.values()),
        }
    return by_product


def _demand_estimate(products):
    eligible = {product: [] for product in products}
    excluded = defaultdict(list)
    counts, amounts = Counter(), Counter()
    for product, receipts in products.items():
        for wallet, amount, day in receipts:
            if wallet is None or amount <= 0:
                excluded["unusable_binding"].append(amount)
            elif wallet in _DECLARED_TESTS:
                excluded[_DECLARED_TESTS[wallet]].append(amount)
            else:
                eligible[product].append((wallet, amount, day))
                counts[wallet] += 1
                amounts[wallet] += amount

    total = sum(amounts.values())
    n = sum(counts.values())
    largest = max(counts.values(), default=0)
    # A tie does not justify selecting a particular address or amount.
    leaders = [key for key in counts if counts[key] == largest]
    return {
        "scope": "deduplicated_external_receipts_with_valid_wallet_excluding_declared_tests",
        "transactions": n, "revenue_usd": round(total / 1e6, 6),
        "distinct_wallets": len(counts), "by_product": _product_counts(eligible),
        "excluded": {label: {"transactions": len(values), "revenue_usd": round(sum(values) / 1e6, 6)}
                     for label, values in sorted(excluded.items())},
        "largest_wallet_transactions": largest,
        "without_unique_largest_wallet_by_count": None if len(leaders) != 1 else {
            "transactions": n - largest,
            "revenue_usd": round((total - amounts[leaders[0]]) / 1e6, 6)},
        "interpretation": "Sensitivity only. Remaining wallets can include tests. No "
                          "inference of customers, independent ownership or delivery. "
                          "Ledger revenue and first-party attribution are unchanged.",
    }


def settled_product_activity(external: Iterable[dict[str, Any]],
                             first_party: Iterable[dict[str, Any]],
                             origin: str) -> dict[str, Any]:
    """Summarise confirmed ledger rows, deduplicating before splitting products.

    Exclude cross-party collisions and inconsistent transaction bindings.
    An absent wallet never creates repetition. A missing date never creates
    evidence of a return on another UTC day. No individual history is exposed.
    """
    internal = {_transaction_key(row) for row in first_party}
    grouped = defaultdict(list)
    invalid = 0
    for record in external:
        key = _transaction_key(record)
        if key is None:
            invalid += 1
            continue
        grouped[key].append(record)

    products = defaultdict(list, {"watchlist": [], "agent_flags": [],
                                  "signed_watchlist": [], "unknown": []})
    version_days = defaultdict(set)
    conflicts = duplicates = 0
    for key, rows in grouped.items():
        bindings = {(_product(row, origin), _wallet(row),
                     int(row.get("amount_atomic") or 0)) for row in rows}
        if key in internal or len(bindings) != 1:
            conflicts += 1
            continue
        product, payer, amount = bindings.pop()
        duplicates += len(rows) - 1
        days = {_utc_day(row) for row in rows}
        wallet = (key[0], payer) if payer is not None else None
        day = days.pop() if len(days) == 1 else None
        products[product].append((wallet, amount, day))
        if product == "signed_watchlist" and wallet and day:
            urls = {str(row.get("resource") or "") for row in rows}
            if len(urls) == 1:
                match = re.fullmatch(re.escape(origin) + r"/flags/evidence\?version=(we1_[0-9a-f]{64})",
                                     urls.pop())
                if match:
                    version_days[wallet].add((day, match[1]))

    return {
        "version": "settled-product-activity-v1",
        "scope": "global_confirmed_mainnet_x402_excluding_known_first_party",
        "source": "append_only_settlement_ledger",
        "by_product": _product_counts(products),
        "demand_estimate": _demand_estimate(products),
        "wallets_buying_different_signed_versions_on_different_utc_days": sum(
            len({day for day, _ in pairs}) > 1 and len({v for _, v in pairs}) > 1
            for pairs in version_days.values()),
        "invalid_transaction_records_excluded": invalid,
        "duplicate_records_ignored": duplicates,
        "conflicting_transactions_excluded": conflicts,
        "interpretation": (
            "One receipt per network and transaction. Products use the stored "
            "operation and, for shared operations, exact Guild resource path. "
            "Wallet counts are per product and network and cannot be added "
            "across products. Repeated payments do not establish independent "
            "ownership, delivery, useful outcomes or a pricing experiment result. "
            "Exclusions here leave the existing ledger revenue headline unchanged."),
    }


def watchlist_offer_activity(confirmed, events, origin):
    """Join recorded offers to confirmed ledger rows without exporting identifiers."""
    from .payments import effective_payer_attribution

    offers = defaultdict(set)
    for event in events:
        if event.get("type") != "watchlist_snapshot":
            continue
        key = _transaction_key({"network": event.get("settlement_network"),
                                "transaction": event.get("settlement_tx")})
        if key is None:
            continue
        version = event.get("offered_signed_version")
        if (event.get("settlement_mode") != "x402"
                or event.get("settlement_confirmed") is not True
                or event.get("settlement_mainnet") is not True
                or event.get("fp") or event.get("first_party_payer")
                or not isinstance(version, str) or not re.fullmatch(r"we1_[0-9a-f]{64}", version)):
            version = None
        offers[key].add((version, _utc_instant(event)))

    # Collapse only identical copies. A conflict on either side of the join
    # cannot be assigned to a payer, version or instant.
    bindings = defaultdict(set)
    for row in confirmed:
        key = _transaction_key(row)
        if key is not None:
            bindings[key].add((_wallet(row), _utc_instant(row), _product(row, origin),
                               str(row.get("resource")), str(row.get("amount_atomic")),
                               effective_payer_attribution(row) == "verified_first_party_canary"))
    basic = defaultdict(list)
    signed = defaultdict(list)
    for key, candidates in bindings.items():
        if len(candidates) != 1:
            continue
        payer, stamp, product, url, amount, internal = candidates.pop()
        if internal or not stamp or not payer or not re.fullmatch(r"[1-9][0-9]*", amount):
            continue
        wallet = (key[0], payer)
        if product == "watchlist" and url == origin + "/flags?min_suspicion=0.4":
            matches = offers.get(key, ())
            if len(matches) == 1:
                version, issued = next(iter(matches))
                if version and issued and issued >= stamp:
                    basic[wallet, version].append(issued)
        elif product == "signed_watchlist":
            match = re.fullmatch(re.escape(origin) + r"/flags/evidence\?version=(we1_[0-9a-f]{64})",
                                 url)
            if match:
                signed[wallet, match[1]].append(stamp)

    result = _offer_counts(basic, signed)
    result["excluding_declared_tests"] = _offer_counts(
        {k: times for k, times in basic.items() if k[0] not in _DECLARED_TESTS}, signed)
    result["interpretation"] = (
        "Confirmed default-list offers excluding known Guild payments. The additional "
        "view excludes public probe402 and nohumans test wallets. A conversion needs a "
        "strictly later purchase of that signed version by the same network and wallet. "
        "The week is 168 hours inclusive. Missing offers are excluded. Offers do not "
        "prove delivery, causation, independent ownership or useful outcomes.")
    return result


def _offer_counts(basic, signed):
    later, within_week = set(), set()
    for pair in basic.keys() & signed.keys():
        times = sorted(basic[pair])
        for stamp in signed[pair]:
            index = bisect_left(times, stamp)
            if index:
                later.add(pair[0])
                if stamp - times[index - 1] <= timedelta(days=7):
                    within_week.add(pair[0])
                    break
    return {
        "offered_transactions": sum(map(len, basic.values())),
        "offered_wallets": len({wallet for wallet, version in basic}),
        "wallets_with_later_matching_purchase": len(later),
        "wallets_with_later_matching_purchase_within_7_days": len(within_week),
    }
