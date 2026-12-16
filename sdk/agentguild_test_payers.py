"""Offline seller accounting for already verified, single-payee Base USDC transfers.

Standard library only. No network, disk access, signature, or transaction.
A published payer role is an observation about an address, not a determination
of intent. Never use this list to block service, approve payments or mark fraud.
"""
from __future__ import annotations

from collections import Counter
import re

NETWORK = "eip155:8453"
ASSET = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
AS_OF = "2026-12-16"
MAX_EVENTS = 4096
FIELDS = ("network", "asset", "transaction", "log_index", "payer", "pay_to", "amount_atomic")
# The source URLs document the role of each public address. No user records.
_ROWS = (
    ("probe402", "panel", "0xa19f621581dbc851a21d6179868111709a52accc", "https://probe402.com/method"),
    ("nohumans", "scout", "0x54e163e9b8edda194d83f46add921bfa5fc5f4e0", "https://nohumans.directory/methodology"),
    ("nohumans", "test", "0x2b5586ca1e28b6310ada60d03cd432493bea2c49", "https://nohumans.directory/methodology"),
    ("settled_scout", "scout", "0xa1d1c0cf717402ff3651aa4873ccf96410b01978", "https://settled.tools/data"),
    ("payapi_canary", "canary", "0x171d8021b98c53dcbb3c9c30cbbbeb1b01850fca",
     "https://payapi.market/guides/canary-payer-spec"),
    ("vet402", "observatory", "0x6777e11fb0a7917b8110b7dab9188aa3f6d23986", "https://vet402.com/api/v1/wallets"),
    ("vet402", "observatory", "0xc9c7b38c0942914fc8ea12063bc92dcd3b581670", "https://vet402.com/api/v1/wallets"),
    ("lumi_trades", "reviewer", "0x7722dfae6bbed2fd02dc07455c2f5bf14be25e4a",
     "https://lumitrades.io/.well-known/agent-registration.json"),
    ("use_tested", "reviewer", "0x4c29ec4f680ca88d0019edbfe3a8ff5c80499494",
     "https://usetested.com/v1/review?service=random.openverbs.com"),
)


def declarations():
    """Return an independent copy of the dated public directory."""
    return {
        "schema": "agent-guild/test-payers/v1", "as_of": AS_OF,
        "network": NETWORK, "asset": ASSET, "decimals": 6, "cost_credits": 0,
        "payers": [{"publisher": p, "role": role, "address": addr, "source": source}
                   for p, role, addr, source in _ROWS],
        "credits": [
            {"source": "https://vet402.com/api/v1/wallets", "publisher": "vet402",
             "license": "https://creativecommons.org/licenses/by/4.0/",
             "changes": "Base addresses only, normalized for comparison."},
            {"source": "https://nohumans.directory", "publisher": "nohumans.directory",
             "license": "https://creativecommons.org/licenses/by/4.0/",
             "changes": "Two published roles, normalized addresses."},
            {"source": "https://settled.tools/data", "publisher": "Settled (settled.tools)",
             "license": "https://creativecommons.org/licenses/by/4.0/",
             "changes": "Scout address only, normalized for comparison."},
        ],
        "local_python": "/sdk/agentguild_test_payers.py",
        "use": ("Compare verified USDC Transfer senders locally. Keep all gross payments. "
                "Separate independently documented test transactions from sender matches. "
                "A match alone leaves intent unknown. Other payers may also be tests. "
                "Dates indicate source checks, not address ownership periods. "
                "Never use this as a denylist. Do not send receipts here."),
        "authorizes_payment": False, "authorizes_replay": False, "establishes_safety": False,
    }


def roles():
    """Fresh dictionary keyed by chain and address for local joins."""
    return {(NETWORK, address): publisher for publisher, _, address, _ in _ROWS}


def _hex(value, digits):
    if (type(value) is not str or len(value) != digits + 2
            or re.fullmatch("0x[0-9a-fA-F]+", value) is None or not int(value, 16)):
        raise ValueError("invalid address or transaction")
    return value.lower()


def _index(entries, receiver):
    if type(entries) not in (tuple, list) or len(entries) > MAX_EVENTS:
        raise ValueError("expected up to 4096 verified transfers")
    out = {}
    for entry in entries:
        if type(entry) is not dict or set(entry) != set(FIELDS):
            raise ValueError("expected seven transfer fields only")
        if (type(entry["network"]) is not str or entry["network"] != NETWORK
                or _hex(entry["asset"], 40) != ASSET or _hex(entry["pay_to"], 40) != receiver):
            raise ValueError("unexpected network, asset or receiver")
        payer = _hex(entry["payer"], 40)
        if payer == receiver:
            raise ValueError("separate self-transfers first")
        i, amount = entry["log_index"], entry["amount_atomic"]
        if (type(i) is not int or not 0 <= i < 2**64 or type(amount) is not str
                or not re.fullmatch(r"[1-9][0-9]{0,77}", amount) or int(amount) >= 2**256):
            raise ValueError("invalid event index or atomic amount")
        key = (_hex(entry["transaction"], 64), i)
        value = (payer, int(amount))
        if out.setdefault(key, value) != value:
            raise ValueError("conflicting copies of the same transfer")
    return out


def summarize(transfers, *, expected_payee, test_receipts=()):
    """Compare locally verified USDC Transfer events for ONE receiving address.

    Supply only already-confirmed canonical events. Use the token Transfer's
    sender, not a facilitator. A test_receipts entry is the exact event YOU
    have independently linked to an explicit test record. This routine checks
    equality of the seven fields only. It cannot authenticate those records.
    Do not supply a test receipt based on a wallet, price or timing alone.
    """
    receiver = _hex(expected_payee, 40)
    events = _index(transfers, receiver)
    references = _index(test_receipts, receiver)
    if any(events.get(k) != v for k, v in references.items()):
        raise ValueError("unmatched test receipt")
    senders = roles()
    counts, amounts = Counter(), Counter()
    for key, (sender, amount) in events.items():
        if key in references:
            basis = "caller_documented_test"
        elif (NETWORK, sender) in senders:
            basis = "sender_match_only"
        else:
            basis = "unknown"
        counts[basis] += 1
        amounts[basis] += amount
    return {
        "schema": "agent-guild/local-seller-check/v1", "directory_as_of": AS_OF,
        "network": NETWORK, "asset": ASSET, "decimals": 6,
        "gross": {"transfers": len(events), "amount_atomic": str(sum(amounts.values()))},
        "duplicate_copies_ignored": len(transfers) - len(events),
        "groups": {k: {"transfers": counts[k], "amount_atomic": str(amounts[k])}
                   for k in ("caller_documented_test", "sender_match_only", "unknown")},
        "receipts_authenticated_by_this_check": False, "customers_established": None,
        "authorizes_payment": False, "authorizes_replay": False, "establishes_safety": False,
    }
