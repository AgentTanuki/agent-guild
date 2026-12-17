"""Local comparison of a delivery against a separately retained purchase commitment.

This module runs no network, wallet, filesystem or device operations. Do not
create the trusted record from an untrusted delivery. Read the trust boundary
in verifiers/delivery-scope before use. Python 3.10+ standard library only.
"""
from hashlib import sha256
import json
import re

CONTRACT = "agent-guild/expected-delivery/1"
PIN = "agent-guild/local-order/1"
MAX_ITEMS = 4096
MAX_BYTES = 64 * 1024 * 1024
MAX_DOC = 1024 * 1024
CONTEXT = ("issuer", "offer", "revision", "order")
HEX = re.compile("[0-9a-f]{64}")
NAME = re.compile("[A-Za-z0-9][A-Za-z0-9._:-]{0,95}")


def _check(ok):
    if not ok:
        raise ValueError("invalid comparison input")


def _hash(value):
    return sha256(value).hexdigest()


def _hex(value):
    _check(type(value) is str and HEX.fullmatch(value) and value != "0" * 64)


def _name(s):
    _check(type(s) is str and NAME.fullmatch(s))
    return s


def _dump(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _load(raw, schema):
    limit = 2048 if schema == PIN else MAX_DOC
    _check(type(raw) is bytes and 0 < len(raw) <= limit)
    doc = json.loads(raw.decode("ascii"))
    # The byte contract rejects duplicates, alternate whitespace and escapes.
    _check(type(doc) is dict and doc.get("schema") == schema and _dump(doc) == raw)
    fields = {"manifest_sha256"} if schema == PIN else {"preview_sha256", "items"}
    _check(set(doc) == {"schema", *CONTEXT} | fields)
    for key in CONTEXT:
        _name(doc[key])
    if schema == PIN:
        _hex(doc["manifest_sha256"])
        return doc
    if doc["preview_sha256"] is not None:
        _hex(doc["preview_sha256"])
    items = doc["items"]
    _check(type(items) is list and 1 <= len(items) <= MAX_ITEMS)
    seen = set()
    for row in items:
        _check(type(row) is list and len(row) == 2)
        name = _name(row[0])
        _check(name not in seen)
        _hex(row[1])
        seen.add(name)
    return doc


def pin(agreed):
    """Before delivery, pin the exact canonical manifest received through a trusted channel.

    Authenticate and check the terms first. This function provides no origin,
    timestamp, authorization, ownership or independent-storage guarantee.
    """
    m = _load(agreed, CONTRACT)
    return _dump({"schema": PIN, **{k: m[k] for k in CONTEXT}, "manifest_sha256": _hash(agreed)})


def _coverage(items, parts):
    # Preserve repeated labels and position. A dict of supplied IDs would
    # silently discard evidence when a sender repeats a label.
    _check(type(parts) is list and len(parts) <= MAX_ITEMS)
    total = 0
    for part in parts:
        _check(type(part) is tuple and len(part) == 2 and type(part[1]) is bytes)
        _name(part[0])
        total += len(part[1])
        _check(total <= MAX_BYTES)
    expected = dict(items)
    seen, duplicates, unexpected, wrong, matched = set(), set(), set(), set(), set()
    for name, raw in parts:
        if name in seen:
            duplicates.add(name)
        seen.add(name)
        if name not in expected:
            unexpected.add(name)
        elif _hash(raw) != expected[name]:
            wrong.add(name)
        else:
            matched.add(name)
    missing = set(expected) - seen
    ordered = [p[0] for p in parts] == list(expected)
    ok = ordered and not wrong
    return dict(status="matches" if ok else "hold", expected_count=len(items),
                received_count=len(parts), matched_once=len(matched - duplicates),
                order_matches=ordered, missing=sorted(missing), repeated=sorted(duplicates),
                unexpected=sorted(unexpected), changed=sorted(wrong))


def compare(trusted_pin, presented, *, parts, preview=None):
    """Grade only the accepted scope. Caller retains the original trusted pin.

    Inputs are canonical bytes for pin and manifest, an ordered list of
    (ID string, bytes) tuples and optional preview bytes. Labels are opaque.
    The caller must use independent trusted data to check acquisition time,
    content meaning or seller identity. Every outcome keeps funds on hold.
    """
    out = dict(decision="hold", authorized_actions=[], acceptance_proven=False,
               payment_authorized=False, camera_freshness="unknown",
               preview_integrity="not_checked", package_coverage={"status": "not_checked"})
    try:
        expected = _load(trusted_pin, PIN)
        supplied = _load(presented, CONTRACT)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return dict(out, reason="invalid_context")
    out.update(expected_manifest_sha256=expected["manifest_sha256"],
               presented_manifest_sha256=_hash(presented))

    # Evaluate the envelope before inspecting any delivered bytes. Never use
    # a replacement's self-reported digest to establish what was ordered.
    for key in CONTEXT:
        if expected[key] != supplied[key]:
            return dict(out, reason="wrong_" + key)
    if out["presented_manifest_sha256"] != out["expected_manifest_sha256"]:
        return dict(out, reason="manifest_changed")

    if supplied["preview_sha256"] is None:
        out["preview_integrity"] = "outside_scope"
    elif preview is None:
        out["preview_integrity"] = "missing"
    elif type(preview) is bytes and len(preview) <= MAX_BYTES:
        out["preview_integrity"] = "matches" if _hash(preview) == supplied["preview_sha256"] else "changed"
    else:
        out["preview_integrity"] = "invalid"
    try:
        state = _coverage(supplied["items"], parts)
    except ValueError:
        return dict(out, reason="invalid_package")
    out["package_coverage"] = state
    return dict(out, reason="package_matches" if state["status"] == "matches" else "package_differs")
