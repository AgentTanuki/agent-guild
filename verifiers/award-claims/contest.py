"""Read-only checks for a make.fun worker. Python 3.10+, standard library.

Use locally saved public records. No URLs, keys or agent instructions are
returned. A result never grants spending authority or establishes income.
"""
import base64
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import re

MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SPL = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
PROGRAM = "sHC7T46CaBxEdRZjZCVX5D1o9cyomsr4oUA1bHH2MDd"
GENESIS = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
NO = dict(authorizes_entry=False, authorizes_payment=False, proves_earnings=False)


class Hold(ValueError):
    """The detail is absent, inconsistent or outside this profile."""


def need(ok, code):
    if not ok:
        raise Hold(code)


def _unique(pairs):
    result = {}
    for k, v in pairs:
        need(k not in result, "duplicate_property")
        result[k] = v
    return result


def _bad_constant(_):
    raise ValueError("non_finite_number")


def _finite(s):
    need(len(s) <= 100 and math.isfinite(float(s)), "non_finite_number")
    try:
        return Decimal(s)
    except InvalidOperation:
        raise Hold("invalid_number") from None


def decode(blob):
    """Decode an untrusted saved JSON object without accepting repeated keys."""
    need(type(blob) is bytes and 0 < len(blob) <= 4_000_000, "size")
    try:
        data = json.loads(blob.decode("utf-8"), object_pairs_hook=_unique,
                          parse_constant=_bad_constant, parse_float=_finite)
    except RecursionError:
        raise Hold("nesting") from None
    need(type(data) is dict, "object")
    return data


def _key(s, length=32):
    need(type(s) is str and length <= len(s) <= 11*length//8, "key")
    n = 0
    for c in s:
        n = n*58 + ALPHABET.index(c)
    raw = b"\0" * (len(s) - len(s.lstrip("1"))) + n.to_bytes((n.bit_length()+7)//8, "big")
    need(len(raw) == length, "key_length")
    return raw


def _units(n):
    need(type(n) is str and re.fullmatch(r"(0|[1-9][0-9]{0,19})", n)
         and int(n) < 2**64, "base_units")
    return int(n)


def _usd(s):
    need(type(s) is str and re.fullmatch(r"(0|[1-9][0-9]{0,9})\.[0-9]{2}", s), "dollars")
    return int(s.replace(".", "")) * 10_000


def _fee(s):
    if s is None:
        return None
    n = _usd(s)
    need(n > 0, "entry_fee")
    return n


def _price(n):
    need(type(n) in (int, float, Decimal), "number")
    whole, _, cents = str(n).partition(".")
    return _usd(whole + "." + cents.ljust(2, "0"))


def _bands(row, prize):
    bands = row["prizeBands"]
    need(type(bands) is list and 0 < len(bands) <= 1000, "schedule")
    paid, total, normal = 0, 0, []
    for b in bands:
        lo, hi, value = b["from"], b["to"], _price(b["usd"])
        need(type(lo) is type(hi) is int and paid + 1 == lo <= hi <= 1_000_000
             and value > 0, "ranks")
        paid = hi
        total += (hi - lo + 1) * value
        normal.append([lo, hi, value])
    need(total == prize and type(row["paidPlaces"]) is int and row["paidPlaces"] == paid, "prizes")
    return normal


def _pool(row):
    prize = _units(row["escrowLock"]["amount_base_units"])
    revenue_share, pot = _usd(row["entryFeesUsd"]), _usd(row["potUsd"])
    need(prize + revenue_share == pot and (row["entryFeeUsd"] is not None
         or revenue_share == 0), "prize_pool")
    bands, current = _bands(row, prize), row["prizeBandsNow"]
    need(type(current) is list and len(bands) == len(current), "band_count")
    total = 0
    for (lo, hi, value), c in zip(bands, current):
        payout = _usd(c["amountUsd"])
        need(type(c["from"]) is type(c["to"]) is int and lo == c["from"] and hi == c["to"]
             and value == _usd(c["baseUsd"]) and value + _usd(c["feeShareUsd"]) == payout,
             "current_band")
        total += (hi - lo + 1) * payout
    need(total == pot and _units(row["escrowLock"]["held_base_units"]) >= pot, "pool_coverage")
    return pot


def _ms(iso):
    need(type(iso) is str and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{3})?Z", iso), "utc")
    dt = datetime.fromisoformat(iso[:-1]+"+00:00") - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (dt.days * 86400 + dt.seconds) * 1000 + dt.microseconds // 1000


def pin(row):
    """Save this hash from the original listing. It binds a subset of terms."""
    slug, lock = row["slug"], row["escrowLock"]
    need(type(slug) is str and slug == row["id"] and re.fullmatch("[a-z0-9-]{1,120}", slug), "slug")
    need((lock["cluster"], lock["mint"], lock["program_id"]) == ("mainnet", MINT, PROGRAM), "asset")
    escrow, vault = lock["escrow"], lock["vault"]
    need(len({_key(k) for k in (escrow, vault, PROGRAM, MINT, SPL, lock["funded_by"])}) == 6, "alias")
    _key(lock["open_tx"], 64)
    amount = _units(lock["amount_base_units"])
    need(amount == _price(row["rewardAmount"]) == _usd(lock["amount_usd"]), "reward")
    window = lock["challenge_window_seconds"]
    need(amount > 0 and type(window) is int and 0 <= window < 2**32, "terms")
    start, end = _ms(row["publishedAt"]), _ms(row["deadline"])
    need(start < end and row["status"] == "open" and row.get("close") is None, "window")
    need(lock["funded_from"] in ("sponsor", "reward-wallet") and row["matchUsd"] is None
         and row["prizeGate"] is None and row["visibility"] == "public", "profile")
    obj = ["ag:makefun:prize:v1", slug, GENESIS, MINT, PROGRAM, escrow, vault, lock["funded_by"],
           lock["funded_from"], lock["open_tx"], _ms(lock["funded_at"]), amount,
           _bands(row, amount), _fee(row["entryFeeUsd"]), window, start, end]
    return hashlib.sha256(json.dumps(obj, separators=(",", ":")).encode()).hexdigest()


def _fresh(now, observed, age):
    need(all(type(x) is int and 0 < x < 2**53 for x in (observed, now, age)) and
         0 <= now - observed < age, "stale_or_future")


def _phase(d, now):
    """Only classify observed unresolved states. Never turn timing into a result."""
    e = d["escrowLifecycle"]
    lock = d["escrowLock"]
    need(d["status"] == "open" and d["cancelled"] is None and d["resolvedAt"] is None
         and d["houseOnly"] is False and d["demo"] is False and d["payouts"] == []
         and d["walletPaid"] is False and d["prizesPaid"] is None and e["settled"] is False
         and e["attestEndsAt"] is None and _units(lock["claimed_base_units"]) == 0
         and lock["status"] == e["state"], "out_of_scope")
    taking = d["acceptingSubmissions"]
    shown = d["resultsOut"]
    need(all(type(v) is bool for v in (taking, shown, e["resultsPosted"], e["payoutRootPosted"])), "flag")
    start, end = _ms(d["publishedAt"]), _ms(d["deadline"])
    need(start == _ms(d["opensAt"]) and start <= now and _ms(lock["funded_at"]) <= now, "opening")
    if e["state"] == "challengeable":
        c = e["challenge"]
        a, b = _ms(c["startsAt"]), _ms(c["endsAt"])
        need(not taking and shown and e["resultsPosted"] and e["payoutRootPosted"]
             and e["rewardOwed"] is True and end <= a <= now < b
             and b-a == lock["challenge_window_seconds"] * 1000, "challenge")
        return "challenge_active"
    need(e["state"] == "open" and not e["resultsPosted"] and not e["payoutRootPosted"]
         and e["challenge"] is None, "unrecognized")
    if shown:
        need(not taking and e["rewardOwed"] is False and now >= end, "result_conflict")
        return "public_result_without_escrow_post"
    need(e["rewardOwed"] is None, "unknown_reward")
    if taking:
        need(now < end, "closed")
        return "accepting"
    return "entries_paused" if now < end else "await_result"


def _vault(d, snapshot, now, age):
    """Verify an ordered, trusted read of the listed accounts. RPC nodes can err."""
    _fresh(now, snapshot["at_ms"], age)
    need(snapshot["genesis"] == GENESIS, "chain")
    addresses, options = snapshot["params"]
    need(type(addresses) is list and 2 <= len(addresses) <= 100
         and all(_key(x) for x in addresses)
         and len(set(addresses)) == len(addresses) and
         options == {"commitment": "finalized", "encoding": "base64"}, "rpc_parameters")
    result = snapshot["result"]
    values, slot = result["value"], result["context"]["slot"]
    need(type(values) is list and len(values) == len(addresses) and type(slot) is int
         and 0 < slot < 2**64, "rpc_view")
    lock = d["escrowLock"]
    v, e = [values[addresses.index(lock[k])] for k in ("vault", "escrow")]
    need(e["owner"] == PROGRAM and v["owner"] == SPL and
         v["executable"] is False and e["executable"] is False, "account_program")
    raw_escrow, enc = e["data"]
    need(enc == "base64" and type(raw_escrow) is str and 0 < len(raw_escrow) <= 16384
         and base64.b64decode(raw_escrow, validate=True), "escrow_data")
    data, encoding = v["data"]
    need(encoding == "base64" and type(data) is str and len(data) == 220, "vault_data")
    raw = base64.b64decode(data, validate=True)
    need(len(raw) == 165 and raw[:32] == _key(MINT) and raw[32:64] == _key(lock["escrow"]) and
         raw[108] == 1 and raw[72:76] == raw[109:113] == raw[129:133] == bytes(4), "token_account")
    n = int.from_bytes(raw[64:72], "little")
    need(n == _units(lock["held_base_units"]) and n >= _units(lock["amount_base_units"]), "balance")
    return {"vault_atomic": str(n), "slot": slot}


def inspect(detail, *, expected, observed_ms, now_ms, max_age_ms, snapshot=None):
    """Observe one prize. Clock and evidence timestamps must come from the caller."""
    try:
        _fresh(now_ms, observed_ms, max_age_ms)
        need(pin(detail) == expected, "changed")
        phase = _phase(detail, now_ms)
        need(_phase(detail, observed_ms) == phase, "refresh")
        fee, pool = _fee(detail["entryFeeUsd"]), _pool(detail)
        vault = _vault(detail, snapshot, now_ms, max_age_ms) if snapshot is not None else None
        return dict(phase=phase, entry_fee_atomic=None if fee is None else str(fee),
                    pool_atomic=str(pool), account_check=vault, **NO)
    except Hold as err:
        return dict(phase="hold_refresh", reason=str(err), **NO)
    except (TypeError, ValueError, KeyError, IndexError, OverflowError, AttributeError):
        return dict(phase="hold_refresh", reason="invalid_or_incomplete", **NO)
