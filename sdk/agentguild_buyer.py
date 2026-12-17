"""Local buyer criteria for AG's versioned signed watchlist. Python 3.10+.

Only public evidence, a caller-pinned policy and trusted clock bounds go in.
No wallet, login, network, file writes, payment decision or retry capability.
"""
import base64
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re

from .agentguild_watchlist import _key, _instant, _unique, verify_signed

ORIGIN = "https://agent-guild-5d5r.onrender.com"
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
NETWORK = "eip155:8453"
_AGES = {"1d": 86400, "7d": 604800, "30d": 2592000, "90d": 7776000}
_PINS = {"watchlist_id", "version", "issuer", "pay_to", "max_atomic", "max_age_seconds", "order_sha256"}
_ERRORS = (TypeError, ValueError, KeyError, AttributeError, OverflowError, RecursionError, ImportError)


def _need(condition):
    if not condition:
        raise ValueError("invalid observation")


def _count(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def _result(reason, **facts):
    return dict(state="review_only" if reason == "checks_passed" else "hold", reason=reason,
                authorizes_payment=False, authorizes_replay=False, establishes_safety=False,
                **facts)


def _invalid(_):
    raise ValueError("non-integer number")


def _read(raw):
    _need(type(raw) is bytes and 0 < len(raw) <= 65536)
    x = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid,
                   parse_float=_invalid)
    _need(type(x) is dict)
    return x


def _pin(policy):
    _need(type(policy) is dict and set(policy) == _PINS)
    for name, prefix in (("version", "we1_"), ("watchlist_id", "wl1_"), ("order_sha256", "")):
        _need(type(policy[name]) is str and re.fullmatch(prefix + "[a-f0-9]{64}", policy[name]))
    _need(type(policy["pay_to"]) is str and re.fullmatch("0x[0-9a-fA-F]{40}", policy["pay_to"])
          and int(policy["pay_to"], 16) > 0)
    _need(_count(policy["max_atomic"]) and _count(policy["max_age_seconds"]))
    _key(policy["issuer"])
    data = json.dumps(policy, separators=(",", ":"), sort_keys=True).encode()
    return sha256(b"AG/buyer/1\0" + data).hexdigest()


def _bounds(pair):
    _need(type(pair) is tuple and len(pair) == 2 and
          all(type(t) is datetime and t.tzinfo is timezone.utc for t in pair))
    _need(pair[0] <= pair[1])
    return pair


def _preview(raw, policy, clock):
    lo, hi = _bounds(clock)
    p = _read(raw)
    n = p["count"]
    size = p["coverage"]["flagged_count"]
    _need(_count(p["preview_cost_credits"]) and p["preview_cost_credits"] == 0 and
          p["preview"] == "/flags/preview" and p["threshold"] == "0.4" and
          p["availability"] == "available" and _count(n) and _count(size) and n == size > 0)
    if p["watchlist_id"] != policy["watchlist_id"] or p["version"] != policy["version"]:
        return "preview_changed"
    _need(p["evidence_url"] == "/flags/evidence?version=" + policy["version"])
    a = p["evidence_age"]
    observed = _instant(a["checked_at"])
    if observed > lo or hi - observed > timedelta(minutes=5):
        return "preview_clock"
    width = _AGES[a["window"]]
    _need(_count(a["max_age_seconds"]) and a["max_age_seconds"] == width and
          _count(a["subjects"]) and a["subjects"] == n)
    parts = [a[k] for k in ("within_age_limit", "older_than_limit", "undated", "invalid_date", "future")]
    _need(all(_count(v) for v in parts) and sum(parts) == n)
    recent, old, *unknown = parts
    if any(unknown):
        return "missing_dates"
    _need(a["all_subjects_recent"] is (recent == n))
    limit = policy["max_age_seconds"]
    if old and width >= limit:
        return "evidence_too_old"
    # An aggregate at the boundary can age out between preview and dispatch.
    if old or width + (hi - observed).total_seconds() > limit:
        return "insufficient_age_bound"
    return "checks_passed"


def _decode(value, *, url=False):
    _need(type(value) is str and 0 < len(value) <= 98304)
    if url:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        _need(base64.urlsafe_b64encode(raw).decode().rstrip("=") == value)
    else:
        raw = base64.b64decode(value, validate=True)
        _need(base64.b64encode(raw).decode() == value)
    return raw


def _offer(header, policy, clock):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    lo, hi = _bounds(clock)
    x = _read(_decode(header))
    endpoint = ORIGIN + "/flags/evidence?version=" + policy["version"]
    ext = x["extensions"]
    _need(type(x["x402Version"]) is int and x["x402Version"] == 2 and
          x["resource"]["url"] == endpoint and
          ext["bazaar"]["info"]["input"] == dict(type="http", method="GET",
                                                  queryParams={"version": policy["version"]}))
    offers = ext["offer-receipt"]["info"]["offers"]
    _need(type(offers) is list and type(x["accepts"]) is list)
    quote, = offers
    item, = x["accepts"]
    _need(quote["format"] == "jws" and type(quote["acceptIndex"]) is int and quote["acceptIndex"] == 0)
    h, p, sig = quote["signature"].split(".")
    kid = "did:web:" + ORIGIN[8:] + "#" + policy["issuer"][8:]
    _need(_read(_decode(h, url=True)) == {"alg": "EdDSA", "kid": kid})
    key = Ed25519PublicKey.from_public_bytes(_key(policy["issuer"]))
    try:
        key.verify(_decode(sig, url=True), (h + "." + p).encode("ascii"))
    except InvalidSignature as exc:
        raise ValueError("invalid offer") from exc
    terms = _read(_decode(p, url=True))
    expires = terms["validUntil"]
    _need(_count(expires) and type(terms["version"]) is int)
    deadline = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=expires)
    if not hi < deadline <= lo + timedelta(seconds=301):
        return "offer_clock", None
    amount = item["amount"]
    payee = item["payTo"]
    _need(type(amount) is str and re.fullmatch("[1-9][0-9]{0,15}", amount) and _count(int(amount))
          and type(payee) is str and re.fullmatch("0x[0-9a-fA-F]{40}", payee))
    expected = dict(scheme="exact", network=NETWORK, asset=USDC, payTo=payee, amount=amount)
    _need(terms == dict(version=1, validUntil=expires, resourceUrl=endpoint, **expected) and
          item == dict(maxTimeoutSeconds=300, extra={"name": "USD Coin", "version": "2"}, **expected))
    if payee.lower() != policy["pay_to"].lower():
        return "different_recipient", None
    if int(amount) > policy["max_atomic"]:
        return "over_budget", int(amount)
    return "checks_passed", int(amount)


def screen(policy, *, preview, clock, prior, payment_required=None):
    """Inspect an unpaid preview, then optionally one x402 v2 PAYMENT-REQUIRED header.

    prior must be 'never_attempted' from a trusted shared order record.
    Reusing this function cannot establish that state or reserve an order.
    """
    if type(prior) is not str or prior != "never_attempted":
        return _result("reconcile_first")
    try:
        digest = _pin(policy)
        why = _preview(preview, policy, clock)
    except _ERRORS:
        return _result("invalid_policy_clock_or_preview")
    if why != "checks_passed":
        return _result(why)
    if payment_required is None:
        return _result("need_current_offer")
    try:
        why, amount = _offer(payment_required, policy, clock)
        _need(_pin(policy) == digest)
        return _result(why, atomic_usdc=amount, policy_sha256=digest)
    except _ERRORS:
        return _result("unverified_offer")


def _assess(raw, policy, pair):
    # The issued window is a single interval and dates in this pinned document
    # are fixed. Testing both endpoints covers all intermediate instants.
    lo, hi = _bounds(pair)
    verdicts = [verify_signed(raw, expected_watchlist_id=policy["watchlist_id"],
                              expected_version=policy["version"], expected_issuer=policy["issuer"],
                              now=t, max_age_seconds=policy["max_age_seconds"])
                for t in (lo, hi)]
    if not all(r.get("issuer_authenticated") and r.get("matches_pinned_content") for r in verdicts):
        return "unverified_export"
    if not all(r["in_validity_window"] for r in verdicts):
        return "outside_export_window"
    if not all(r["evidence"]["all_subjects_recent"] for r in verdicts):
        return "age_condition_unmet"
    return "condition_met"


def receipt(policy, *, raw, observed):
    """Build a local observation. Append to independent storage on receipt.

    Whoever supplies the clock can backdate it. This is not a seller receipt,
    a proof of arrival, a dispute ruling or a substitute for a settlement log.
    """
    lo, hi = _bounds(observed)
    _need(type(raw) is bytes and 0 < len(raw) <= 2 * 1024 * 1024)
    return dict(policy_sha256=_pin(policy), export_sha256=sha256(raw).hexdigest(),
                earliest=lo.isoformat(), latest=hi.isoformat())


def receipt_id(saved):
    """Retain this digest with the buyer, outside the sender's control."""
    _need(type(saved) is dict and set(saved) == {"policy_sha256", "export_sha256", "earliest", "latest"})
    for k in ("policy_sha256", "export_sha256"):
        _need(type(saved[k]) is str and re.fullmatch("[0-9a-f]{64}", saved[k]))
    lo, hi = _bounds((_instant(saved["earliest"]), _instant(saved["latest"])))
    _need(lo.isoformat() == saved["earliest"] and hi.isoformat() == saved["latest"])
    data = json.dumps(saved, separators=(",", ":"), sort_keys=True).encode()
    return sha256(b"AG/observation/1\0" + data).hexdigest()


def review(policy, *, raw, saved, expected_receipt_id, clock):
    """Evaluate a trusted, separately stored observation and the proposed use time."""
    try:
        _need(type(expected_receipt_id) is str and receipt_id(saved) == expected_receipt_id)
        then = _instant(saved["earliest"]), _instant(saved["latest"])
        _need(receipt(policy, raw=raw, observed=then) == saved)
        original = _assess(raw, policy, then)
    except _ERRORS:
        return _result("unbound_receipt")
    try:
        lo, hi = _bounds(clock)
        _need(then[1] <= lo)
        current = _assess(raw, policy, (lo, hi))
        _need(receipt(policy, raw=raw, observed=then) == saved and receipt_id(saved) == expected_receipt_id)
    except _ERRORS:
        current = "clock_or_binding_uncertain"
    if original != "condition_met":
        reason = "hold_delivery"
    elif current != "condition_met":
        reason = "hold_current_use"
    else:
        reason = "checks_passed"
    return _result(reason, at_observation=original, at_use=current)
