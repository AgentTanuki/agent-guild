"""Choose a free inspection, then check an AG catalogue HEAD price offline.

No sockets, wallet or payment code. A slot indexes a trusted local shortlist,
never an endpoint read from a directory. Uses Python 3.10+ and cryptography.
"""
import base64
import json
import re
from urllib.parse import parse_qsl, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ORIGIN = "https://agent-guild-5d5r.onrender.com"
_PATHS = {
    "flags": "/flags?min_suspicion=0.4",
    "search": "/search?capability=fact-check&limit=20&min_trust=0",
    "check": "/check?capability=fact-check&signed=false&ttl_seconds=3600",
    "preflight": "/preflight/deep?url=https%3A%2F%2Fagent-guild-5d5r.onrender.com%2Fa2a",
    "signed": "/check?capability=fact-check&signed=true&ttl_seconds=3600",
}
_KID = "did:web:agent-guild-5d5r.onrender.com#z6MkkSis851QCeP153LUWrxgSKRkSgy91BpUv5geXN7z4P6R"
_KEY = bytes.fromhex("5902dd9c1599a603ca0280c6336f44ea2214963278862571f03a2efd0ed43c5a")
_PUBLIC = Ed25519PublicKey.from_public_bytes(_KEY)
_PAYEE = "0xaa4E3ba0Eb5f564cAb54dDC08f5BaAfb3D4cA8E5"
_ASSET = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
_HOLD = {"authorizes_payment": False, "executable": False, "authorizes_retry": False}


def _need(condition):
    if not condition:
        raise ValueError("unsupported input")


def _cap(n):
    _need(type(n) is int and 0 <= n <= 2**53 - 1)


def _reject(_):
    raise ValueError("invalid number")


def _unique(items):
    obj = {}
    for k, v in items:
        _need(k not in obj)
        obj[k] = v
    return obj


def _json(data, *, examples=False):
    # The catalogue includes fractional examples. Never convert them to
    # price inputs, or let a float compare equal to an integer field.
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique,
                      parse_constant=_reject, parse_float=(lambda _: object()) if examples else _reject)


def _hint(text):
    if text is None:
        return None
    _need(type(text) is str and len(text) <= 17 and
          re.fullmatch(r"(0|[1-9][0-9]{0,9})(\.[0-9]{1,6})?", text))
    whole, _, frac = text.partition(".")
    return int(whole) * 10**6 + int(frac.ljust(6, "0"))


def select(groups, cap, *, objective):
    """Use original decimal token strings, with None for an absent field.

    Each group refers to the same exact operation at one trusted provider.
    Only pass providers already eligible for a free, non-executing read.
    Caller supplies tie order, currency normalization and read authority.
    """
    hold = dict(_HOLD, inspect_slot=None, unverified_alternates=[])
    try:
        _cap(cap)
        _need(type(objective) is str and objective in ("clarify", "confirm"))
        _need(type(groups) is list and 1 <= len(groups) <= 32)
        within, disputed = [], []
        for i, group in enumerate(groups):
            _need(type(group) is list and 1 <= len(group) <= 8)
            levels = {_hint(h) for h in group}
            if len(levels) > 1:
                disputed.append(i)
            elif None not in levels and min(levels) <= cap:
                within.append((min(levels), i))
    except (TypeError, ValueError):
        return dict(hold, reason="invalid_profile")
    slots = [i for _, i in sorted(within)]
    if objective == "clarify" and disputed and slots:
        return dict(hold, inspect_slot=disputed[0], unverified_alternates=slots,
                    reason="disputed_with_fallback")
    if slots:
        return dict(hold, inspect_slot=slots[0], unverified_alternates=slots[1:],
                    reason="lowest_consistent_hint")
    return dict(hold, reason="no_plausible_fallback")


def target(resource):
    """Only the five public catalogue examples. No caller-chosen URLs."""
    _need(type(resource) is str and resource in _PATHS)
    return ORIGIN + _PATHS[resource]


def binding(intent, resource):
    """Pin one exact free read in a separately provisioned StatusJournal."""
    _need(type(intent) is bytes and len(intent) == 32)
    return b"ag-quote-v1\x00" + intent + b"\x00HEAD\x00" + target(resource).encode("ascii")


def plan(journal, intent, resource, *, deadline):
    """Coordinator only. Provision once per original inspection budget."""
    journal.watch(intent, binding(intent, resource), max_reads=1, min_interval=1, deadline=deadline)


def inspect_once(journal, intent, resource, *, read_head, verified_free_read=False,
                 payment_disabled=False, redirects_disabled=False):
    """Consume a slot before asking the trusted adapter for one HEAD.

    The caller supplies a trusted, single-request transport with no retries.
    Losing workers get Hold. Return evidence to the coordinator for screen().
    This records the read budget only and does not authenticate a reply.
    """
    route = binding(intent, resource)
    claim = journal.claim(intent, route, verified_free_read=verified_free_read,
                          payment_disabled=payment_disabled, redirects_disabled=redirects_disabled)
    try:
        return read_head(target(resource))
    finally:
        journal.record(intent, route, claim, outcome="inconclusive")


def _decode(s, *, url=False):
    _need(type(s) is str and 0 < len(s) <= 16384)
    if url:
        raw = base64.b64decode(s + "=" * (-len(s) % 4), altchars=b"-_", validate=True)
        _need(base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") == s)
    else:
        raw = base64.b64decode(s, validate=True)
        _need(base64.b64encode(raw).decode("ascii") == s)
    return raw


def _price(url, header):
    x = _json(_decode(header), examples=True)
    _need(type(x["x402Version"]) is int and x["x402Version"] == 2 and
          x["resource"]["url"] == url and type(x["error"]) is str and
          x["error"].startswith("discovery_only:"))
    ext = x["extensions"]
    info = ext["agent-guild-discovery"]["info"]
    _need(info["discovery_only"] is True and info["executable"] is False)
    query = dict(parse_qsl(urlsplit(url).query, strict_parsing=True))
    _need(ext["bazaar"]["info"]["input"] ==
          dict(type="http", method="GET", queryParams=query))
    offers = ext["offer-receipt"]["info"]["offers"]
    _need(type(offers) is list and type(x["accepts"]) is list)
    offer, = offers
    item, = x["accepts"]
    _need(offer["format"] == "jws" and type(offer["acceptIndex"]) is int and
          offer["acceptIndex"] == 0 and type(offer["signature"]) is str)
    h, p, s = offer["signature"].split(".")
    _need(_json(_decode(h, url=True)) == {"alg": "EdDSA", "kid": _KID})
    _PUBLIC.verify(_decode(s, url=True), (h + "." + p).encode("ascii"))
    claims = _json(_decode(p, url=True))
    n, end = item["amount"], claims["validUntil"]
    _need(type(n) is str and re.fullmatch("[1-9][0-9]{0,15}", n))
    _cap(int(n))
    terms = dict(scheme="exact", network="eip155:8453", asset=_ASSET, payTo=_PAYEE, amount=n)
    _need(type(end) is int and type(claims["version"]) is int and
          claims == dict(version=1, validUntil=end, resourceUrl=url, **terms) and
          item == dict(maxTimeoutSeconds=300, extra={"name": "USD Coin", "version": "2"}, **terms))
    return int(n), end


def screen(resource, cap, *, observation, clock):
    """Screen only the advertised price. All transport evidence is caller-trusted.

    clock = [earliest, latest] trusted *current* Unix seconds including
    uncertainty. An independently delivered header must be rechecked now.
    """
    try:
        _cap(cap)
        url = target(resource)
        _need(type(clock) is list and len(clock) == 2 and
              all(type(t) is int for t in clock) and 0 < clock[0] <= clock[1] < 2**32)
        o = observation
        _need(type(o) is dict and set(o) == {"url", "method", "status", "payment_required"} and
              o["url"] == url and o["method"] == "HEAD" and type(o["status"]) is int and
              o["status"] == 402 and type(o["payment_required"]) is list)
        h, = o["payment_required"]
        n, end = _price(url, h)
        if not clock[1] < end <= clock[0] + 301:
            return dict(_HOLD, reason="unusable_clock")
        return dict(_HOLD, reason="fits_price_cap" if n <= cap else "over_price_cap",
                    atomic_usdc=n, expires=end)
    except (InvalidSignature, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        return dict(_HOLD, reason="unverified")
