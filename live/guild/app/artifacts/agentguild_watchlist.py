"""Compare a saved default AG watchlist with a separately pinned preview.

Python 3.10+. Basic checks use the standard library. Signed evidence also
needs cryptography. No network, payment, replay, URL handling or disk writes.
See docs/WATCHLIST.md for the scope of each check.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_MAX_BYTES = 2 * 1024 * 1024
_MAX_INT = 2**53 - 1
_ROW = set("agent_id name suspicion reasons cluster_id".split())
_DOC = set(("contract watchlist_id min_suspicion flagged context coverage scope "
            "issuer version issued_at expires_at").split())


def _require(ok):
    if not ok:
        raise ValueError("invalid watchlist")


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _fraction(text):
    # The service rounds watchlist scores to three places. Fail closed on
    # numbers that would lose precision when parsed into the signed profile.
    _require(re.fullmatch(r"(?:0\.[0-9]{1,3}|1\.0{1,3})", text))
    return float(text)


def _parse(raw):
    _require(type(raw) is bytes and 0 < len(raw) <= _MAX_BYTES)
    item = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                      parse_float=_fraction, parse_constant=_fraction)
    _require(type(item) is dict)
    return item


def _count(value):
    return type(value) is int and 0 <= value <= _MAX_INT


def _text(s):
    return type(s) is str and bool(s)


def _canonical(doc):
    """AGI-1 subset for watchlist objects. ASCII field names, Unicode values."""
    def clean(x, depth):
        _require(depth <= 8)
        if type(x) is dict:
            _require(all(k.isascii() for k in x))
            return {k: clean(v, depth+1) for k, v in x.items()}
        if type(x) is list:
            return [clean(i, depth+1) for i in x]
        if type(x) is float:
            return int(x) if x.is_integer() else x
        _require(type(x) in (bool, str) or x is None or _count(x))
        return x

    return json.dumps(clean(doc, 0), sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def _list(doc, pin):
    _require(_text(pin) and re.fullmatch("wl1_[0-9a-f]{64}", pin))
    _require(doc["min_suspicion"] == "0.4" and doc["watchlist_id"] == pin)
    rows = doc["flagged"]
    _require(type(rows) is list)
    ids = []
    for row in rows:
        _require(type(row) is dict and set(row) == _ROW)
        _require(_text(row["agent_id"]) and type(row["name"]) is str)
        score = row["suspicion"]
        _require(type(score) in (int, float) and 0.4 <= score <= 1)
        _require(row["cluster_id"] is None or _count(row["cluster_id"]))
        _require(type(row["reasons"]) is list and all(type(s) is str for s in row["reasons"]))
        ids.append(row["agent_id"])
    _require(len(set(ids)) == len(ids))
    material = {"min_suspicion": doc["min_suspicion"], "flagged": rows}
    _require("wl1_" + sha256(_canonical(material)).hexdigest() == pin)
    return ids


def _report(state, **facts):
    return dict(state=state, **facts, authorizes_payment=False, authorizes_replay=False,
                establishes_safety=False)


def verify_basic(raw, *, expected_watchlist_id):
    """Check the five advertised fields and the content pin. No issuer authentication."""
    try:
        d = _parse(raw)
        c = d["citation"]
        _require(type(c) is dict and c["optional"] is True and _text(c["report"]) and _text(c["verify"]))
        ids = _list(d, expected_watchlist_id)
        _require(_count(d["count"]) and d["count"] == len(ids))
        return _report("snapshot_match", count=len(ids), issuer_authenticated=False,
                       matches_pinned_content=True)
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
        return _report("hold", reason="unverified_snapshot")


def _key(pin):
    _require(_text(pin) and re.fullmatch(r"did:key:z[1-9A-HJ-NP-Za-km-z]{46,48}", pin))
    value = 0
    for ch in pin[9:]:
        value = value * 58 + _B58.index(ch)
    raw = value.to_bytes(34, "big")
    _require(raw[:2] == b"\xed\x01" and not pin[9:].startswith("1"))
    return raw[2:]


def _instant(text):
    _require(_text(text) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)", text))
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _ages(d, ids, issued, now, limit):
    seen = d["context"]
    _require(type(seen) is list and len(seen) == len(ids) > 0)
    dates = []
    for agent, record in zip(ids, seen):
        _require(type(record) is dict and record["agent_id"] == agent)
        for field in ("verified_incoming", "distinct_nonself_reviewers", "known_first_party_reviewers",
                      "linked_delivery_tasks"):
            _require(_count(record[field]))
        _require(type(record["known_first_party"]) is bool)
        _require(record["known_first_party_reviewers"] <= record["distinct_nonself_reviewers"]
                 <= record["verified_incoming"])
        _require(record["linked_delivery_tasks"] <= record["verified_incoming"])
        if record["latest_included_at"] is not None:
            observed = _instant(record["latest_included_at"])
            _require(observed <= issued)
            dates.append(observed)
    c = d["coverage"]
    _require(type(c) is dict)
    for field, expected in (
            ("flagged_count", len(ids)),
            ("known_first_party_count", sum(x["known_first_party"] for x in seen)),
            ("with_nonself_reviews", sum(x["distinct_nonself_reviewers"] > 0 for x in seen)),
            ("with_linked_delivery", sum(x["linked_delivery_tasks"] > 0 for x in seen))):
        _require(_count(c[field]) and c[field] == expected)
    if dates:
        _require(_instant(c["latest_included_at"]) == max(dates))
    else:
        _require(c["latest_included_at"] is None)
    # Assess the newest included evidence for EACH subject, not the newest
    # timestamp across the entire list or the export's issue time.
    recent = sum(0 <= (now - x).total_seconds() <= limit for x in dates)
    return dict(subjects=len(ids), within_age_limit=recent, undated=len(ids)-len(dates),
                older_than_limit=sum((now-x).total_seconds() > limit for x in dates),
                all_subjects_recent=recent == len(ids))


def verify_signed(raw, *, expected_watchlist_id, expected_version, expected_issuer,
                  now, max_age_seconds):
    """Verify a saved AGWL-1 export against trusted pins and the caller's UTC clock.

    max_age_seconds is the local maximum age of each subject's newest evidence.
    This says nothing about the quality or independence of that evidence.
    """
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return _report("hold", reason="cryptography_unavailable")
    try:
        _require(type(now) is datetime and now.utcoffset() is not None and _count(max_age_seconds))
        clock = now.astimezone(timezone.utc)
        r = _parse(raw)
        _require(set(r) == {"document", "signature"})
        d, sig = r["document"], r["signature"]
        _require(type(d) is dict and set(d) == _DOC and d["contract"] == "AGWL-1/1.0")
        _require(d["issuer"] == expected_issuer and d["version"] == expected_version and _text(d["scope"]))
        _require(_text(sig) and re.fullmatch("[0-9a-f]{128}", sig))
        public = Ed25519PublicKey.from_public_bytes(_key(expected_issuer))
        public.verify(bytes.fromhex(sig), _canonical(d))
        body = {k:v for k,v in d.items() if k not in ("version", "issuer", "issued_at", "expires_at")}
        _require("we1_" + sha256(_canonical(body)).hexdigest() == expected_version)
        ids = _list(d, expected_watchlist_id)
        issued, expires = _instant(d["issued_at"]), _instant(d["expires_at"])
        _require(expires - issued == timedelta(days=1))
        ages = _ages(d, ids, issued, clock, max_age_seconds)
        active = issued <= clock < expires
        state = "signed_match" if active and ages["all_subjects_recent"] else "hold"
        return _report(state, issuer_authenticated=True, matches_pinned_content=True,
                       in_validity_window=active, evidence=ages)
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError, InvalidSignature):
        return _report("hold", reason="unverified_export")
