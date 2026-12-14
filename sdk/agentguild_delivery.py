"""Read a saved vet402 receipt history locally. Python 3.10+ and cryptography.

An outside monitor's report cannot settle your order. This reader has no
network, wallet, trust-on-first-use, payment, seller callback or retry path.
See docs/DELIVERY_OBSERVATIONS.md for scope, key pin and source attribution.
"""
import argparse
import base64
from datetime import datetime
from hashlib import sha256
import json
import re
import sys

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# Pinned independently of the record, checked against vet402/cli/verify-proof.ts
# Git blob f033665826b440e0b603e77eccbeb1136e766486. Stop on rotation.
KID = "33029d55879f679b"
PUBLIC = "uwSSBs_zJtP7eVOQPiOiCuUq8DYRorsB2gbNsYNRojw"
TOKEN = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
DIGEST = re.compile("[0-9a-f]{64}")
FIELDS = frozenset((
    "amount_paid amount_quoted asset attempted_at content_type_match delivery http_status "
    "issued_at method network outcome pay_to payer_ref purchase_id resource_key response_basis "
    "response_bytes response_sha256 rules_version scheme supersedes terms_hash tx_ref type"
).split())
TYPE = "purchase_receipt.v1"


class Hold(ValueError):
    """The saved evidence is unsupported or inconsistent."""


def _check(ok, error):
    if not ok:
        raise Hold(error)


def _match(pattern, value):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def _decode(text, n):
    _check(_match(r"[0-9a-zA-Z_-]{1,100}", text), "encoding")
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    _check(len(raw) == n and base64.urlsafe_b64encode(raw).decode().rstrip("=") == text,
           "encoding")
    return raw


def _canonical(value):
    # JCS subset restricted to the signed fields of this version. No floats,
    # non-ASCII keys or surrogate handling. Reject data outside this profile.
    def supported(x, depth):
        if depth > 3:
            return False
        if type(x) is dict:
            return (len(x) <= 32 and all(type(k) is str and k.isascii()
                    and supported(v, depth + 1) for k, v in x.items()))
        if type(x) is str:
            return x.isascii() and len(x) <= 4096
        return x is None or type(x) is bool or (type(x) is int and abs(x) < 2**53)
    _check(supported(value, 0), "canonical_subset")
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode()


def _time(s):
    _check(_match(r"\d{4}-\d{2}-\d{2}T\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", s), "time")
    return datetime.fromisoformat(s[:-1] + "+00:00")


def _address(a):
    return _match("0x[0-9a-fA-F]{40}", a) and int(a, 16) != 0


def _one(item, purchase):
    _check(type(item) is dict and item["type"] == TYPE, "version")
    doc, sig = item["receipt"], item["signature"]
    _check(type(doc) is dict and set(doc) == FIELDS and doc["type"] == TYPE, "schema")
    _check(type(sig) is dict and sig["kid"] == KID and sig["alg"] == "ed25519", "key")
    payload = b"vet402-purchase-receipt.v1." + _canonical(doc)
    digest = sha256(payload).hexdigest()
    _check(item["receipt_sha256"] == digest, "digest")
    key = Ed25519PublicKey.from_public_bytes(_decode(PUBLIC, 32))
    key.verify(_decode(sig["value"], 64), payload)
    terms = {k: doc[k] for k in ("resource_key", "method", "network", "asset", "scheme", "pay_to")}
    terms.update(v="x402-terms.v1", amount=doc["amount_quoted"])
    _check(doc["terms_hash"] == "x402-terms.v1:" + sha256(_canonical(terms)).hexdigest(), "terms")
    _check(doc["purchase_id"] == purchase, "purchase")
    _check(doc["network"] == "eip155:8453" and doc["asset"].lower() == TOKEN
           and doc["scheme"] is None and doc["method"] in ("GET", "POST"), "rail")
    _check(type(doc["resource_key"]) is str and 0 < len(doc["resource_key"]) <= 2048,
           "resource")
    payer = doc["payer_ref"]
    _check(type(payer) is dict and payer["kind"] == "address" and _address(payer["value"])
           and _address(doc["pay_to"]) and payer["value"].lower() != doc["pay_to"].lower(), "parties")
    _check(_match("[1-9][0-9]{0,77}", doc["amount_quoted"])
           and int(doc["amount_quoted"]) < 2**256, "amount")
    _check(_time(doc["attempted_at"]) <= _time(doc["issued_at"]), "clock")
    _check(doc["supersedes"] is None or _match(DIGEST, doc["supersedes"]), "predecessor")
    tx = doc["tx_ref"]
    _check(type(tx) is dict and tx["kind"] == "tx", "tx_type")
    if doc["outcome"] == "settled":
        _check(_match("0x[0-9a-f]{64}", tx["value"]) and int(tx["value"], 16) != 0
               and doc["amount_paid"] == doc["amount_quoted"], "settled_fields")
    else:
        _check(doc["outcome"] in ("settle_failed", "delivered_no_receipt")
               and tx["value"] is None and doc["amount_paid"] == "0"
               and doc["delivery"] is None, "unresolved_fields")
    code = doc["http_status"]
    _check(type(code) is int and 100 <= code <= 599, "http_status")
    size, body_hash = doc["response_bytes"], doc["response_sha256"]
    if doc["response_basis"] == "full_body":
        _check(type(size) is int and size >= 0 and _match(DIGEST, body_hash), "body_evidence")
    else:
        _check(doc["response_basis"] == "truncated" and size is None and body_hash is None,
               "response_basis")
    _check(doc["delivery"] in (None, "delivered", "not_established", "no_body_observed")
           and type(doc["content_type_match"]) is bool and type(doc["rules_version"]) is str,
           "delivery_fields")
    return digest, doc


def _history(records, purchase, prior):
    _check(_match(ID, purchase), "purchase_id")
    _check(type(records) is list and 1 <= len(records) <= 32, "record_limit")
    docs, child = {}, {}
    for record in records:
        digest, doc = _one(record, purchase)
        if digest in docs:
            continue
        parent = doc["supersedes"]
        _check(parent not in child, "fork")
        docs[digest] = doc
        child[parent] = digest
    if prior is not None:
        _check(_match(DIGEST, prior) and prior in docs, "missing_saved_receipt")
    trail, cursor = [], None
    while cursor in child:
        nxt = child[cursor]
        _check(nxt not in trail, "cycle")
        if cursor is not None:
            left, right = docs[cursor], docs[nxt]
            _check(_time(left["issued_at"]) < _time(right["issued_at"]), "reversed_clock")
            # Never allow an update to discard a transfer or silently change the
            # underlying purchase or observed response. Retain both on conflict.
            allowed = {"delivery", "issued_at", "outcome", "supersedes", "amount_paid",
                       "tx_ref", "rules_version", "content_type_match"}
            _check(all(left[k] == right[k] for k in FIELDS - allowed), "observation_changed")
            if left["outcome"] == "settled":
                _check(right["outcome"] == "settled" and left["tx_ref"] == right["tx_ref"],
                       "settlement_conflict")
        trail.append(nxt)
        cursor = nxt
    _check(len(trail) == len(docs), "incomplete_history")
    return [(key, docs[key]) for key in trail]


def inspect(records, *, purchase_id, previous_sha256=None):
    """Require a complete sequence including any independently saved prior digest.

    Input order is irrelevant. The newest signed record supplied need not be
    the latest published record. No assertion of current delivery or settlement.
    """
    flags = dict(contract="agent-guild/delivery-observation/v1", authorizes_payment=False,
                 authorizes_replay=False, verifies_delivery=False, verifies_transfer=False,
                 requires_fresh_check=True, hold_new_payment=True)
    try:
        ordered = _history(records, purchase_id, previous_sha256)
        latest, doc = ordered[-1]
    except Hold as exc:
        return dict(flags, state="hold", reason=str(exc))
    except (InvalidSignature, KeyError, TypeError, AttributeError, ValueError, RecursionError):
        return dict(flags, state="hold", reason="invalid_record")
    issues = []
    if doc["outcome"] != "settled":
        issues.append("settlement_unresolved")
    if any(r["outcome"] != "settled" for _, r in ordered[:-1]) and doc["outcome"] == "settled":
        issues.append("later_settlement_report")
    if doc["http_status"] != 200:
        issues.append("non_200")
    if doc["http_status"] == 202:
        issues.append("accepted_pending")
    if doc["response_basis"] != "full_body":
        issues.append("incomplete_body")
    elif not doc["response_bytes"]:
        issues.append("empty_body")
    if not doc["content_type_match"]:
        issues.append("content_type_mismatch")
    if doc["delivery"] != "delivered":
        issues.append("delivery_unestablished")
    revisions = [dict(sha256=h, issued_at=r["issued_at"], outcome=r["outcome"]) for h, r in ordered]
    action = ("look_for_later_settlement" if doc["outcome"] != "settled" else
              "match_transfer_and_check_existing_job" if doc["http_status"] == 202 else
              "match_transfer_and_check_delivery")
    return dict(flags, state="observed", next_check=action, flags=issues, history=revisions, selected_sha256=latest,
                attempted_at=doc["attempted_at"], reported_delivery=doc["delivery"],
                reported_outcome=doc["outcome"], reported_status=doc["http_status"],
                body_basis=doc["response_basis"], body_bytes=doc["response_bytes"],
                body_sha256=doc["response_sha256"])


def _unique(items):
    obj = dict(items)
    _check(len(items) == len(obj), "duplicate_key")
    return obj


def read_saved(raw, *, purchase_id, previous_sha256=None):
    """Read a local array, or the saved current/history envelope for one purchase."""
    try:
        _check(type(raw) is bytes and 0 < len(raw) <= 1048576, "input_size")
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if type(obj) is dict:
            _check(obj["purchase_id"] == purchase_id and type(obj["history"]) is list, "envelope")
            obj = obj["history"] + [obj["current"]]
        return inspect(obj, purchase_id=purchase_id, previous_sha256=previous_sha256)
    except (KeyError, ValueError, TypeError, RecursionError):
        return inspect([], purchase_id=purchase_id, previous_sha256=previous_sha256) | {"reason": "input"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--purchase-id", required=True)
    parser.add_argument("--previous-sha256")
    opts = parser.parse_args()
    result = read_saved(sys.stdin.buffer.read(1048577), purchase_id=opts.purchase_id,
                        previous_sha256=opts.previous_sha256)
    print(json.dumps(result, sort_keys=True))
    sys.exit(int(result["state"] == "hold"))
