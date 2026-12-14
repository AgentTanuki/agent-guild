"""Compare two saved, unsigned HTTP 402 challenges locally. Python 3.10+.

No network, file access, signature verification or authorization. Only the v2
PAYMENT-REQUIRED header supplies the offer. An optional JSON body is evidence
about what another client could see. Use one fresh observation per snapshot.
See docs/OFFER_OBSERVATION.md for the exact scope and limitations.
"""
import base64
from hashlib import sha256
import json
import re
import sys
from urllib.parse import urlsplit


class Unsupported(ValueError):
    """An incomplete or unsupported observation. Preserve and check locally."""


def _need(condition, code="invalid_capture"):
    if not condition:
        raise Unsupported(code)


def _reject(_):
    raise Unsupported("unsupported_json_number")


class _DecimalToken(str):
    """Keep incidental decimal spellings exact. Never coerce a price to float."""


def _integer(token):
    _need(len(token) <= 128, "oversize_integer")
    return int(token)


def _unique(pairs):
    obj = dict(pairs)
    _need(len(obj) == len(pairs), "duplicate_field")
    return obj


def _object(raw):
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_reject,
                         parse_int=_integer, parse_float=_DecimalToken)
        _need(type(doc) is dict, "json_object_required")
        _encode(doc)  # Reject lone surrogates even in an incidental field.
        return doc
    except Unsupported:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise Unsupported("invalid_json") from None


def _encode(value, depth=0):
    _need(depth <= 32, "deep_json")
    if type(value) is _DecimalToken:
        return value.encode("ascii")
    if type(value) is dict:
        parts = (_encode(k, depth + 1) + b":" + _encode(value[k], depth + 1) for k in sorted(value))
        return b"{" + b",".join(parts) + b"}"
    if type(value) is list:
        return b"[" + b",".join(_encode(v, depth + 1) for v in value) + b"]"
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _hash(raw):
    return sha256(raw).hexdigest()


def _fingerprint(value):
    return _hash(_encode(value))


def _rows(entries):
    _need(type(entries) is list and 1 <= len(entries) <= 64, "expected_accepts")
    prices = []
    timed = []
    for row in entries:
        _need(type(row) is dict, "invalid_row")
        parts = [row.get(k) for k in ("network", "asset", "amount", "payTo", "scheme")]
        _need(all(type(v) is str and re.fullmatch(r"[!-~]{1,256}", v) for v in parts),
              "invalid_terms")
        amount = parts[2]
        _need(parts[-1] == "exact" and re.fullmatch("[1-9][0-9]{0,77}", amount)
              and int(amount) < 2**256, "unsupported_price")
        legacy = row.get("maxAmountRequired", amount)
        _need(type(legacy) is str and legacy == amount, "contradictory_amounts")
        seconds = row.get("maxTimeoutSeconds")
        _need(type(seconds) is int and 0 < seconds < 2**53, "invalid_timeout")
        prices.append(parts)
        timed.append(parts + [seconds])
    return sorted(prices), sorted(timed)


def _header(headers):
    _need(type(headers) is list and len(headers) == 1, "one_required_header")
    value = headers[0]
    _need(type(value) is str and 1 <= len(value) <= 131072 and value.isascii(), "invalid_header")
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        raise Unsupported("invalid_base64") from None
    _need(base64.b64encode(raw).decode("ascii") == value, "invalid_base64")
    header = _object(raw)
    _need(type(header.get("x402Version")) is int and header["x402Version"] == 2, "expected_v2_header")
    return raw, header


def _check_target(url):
    _need(type(url) is str and re.fullmatch(r"https://[!-~]{1,8192}", url)
          and "#" not in url and "\\" not in url, "expected_https_url")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise Unsupported("invalid_target") from None
    _need(parts.hostname and parts.username is None and port != 0, "invalid_target")


def observe(*, method, url, status, payment_required, body):
    """body is bytes after HTTP content decoding. Supply all like-named headers."""
    _need(type(method) is str and method in ("GET", "POST") and type(status) is int
          and status == 402 and type(body) is bytes and len(body) <= 524288)
    _check_target(url)
    raw, header = _header(payment_required)
    resource = header.get("resource")
    _need(type(resource) is dict and type(resource.get("url")) is str, "missing_resource")
    rows, timed = _rows(header.get("accepts"))
    notes = []
    if resource["url"] != url:
        notes.append("request_resource_mismatch")
    if len({tuple(r) for r in rows}) < len(rows):
        notes.append("repeated_price_tuple")
    side = _object(body) if body else {}
    version = side.get("x402Version")
    if "x402Version" in side:
        _need(type(version) is int and version in (1, 2), "invalid_body_version")
        if version != 2:
            notes.append("different_body_version")
    if "resource" in side and _encode(side["resource"]) != _encode(resource):
        notes.append("different_body_resource")
    for key in ("accepts", "acceptsV2"):
        if key in side and _encode(side[key]) != _encode(header["accepts"]):
            notes.append("different_body_" + key)
    schemas = {k: side[k] for k in ("inputSchema", "outputSchema") if k in side}
    _need(all(type(v) is dict for v in schemas.values()), "unsupported_schema")
    return {
        "http_status": 402, "header_version": 2, "body_version": version, "sources": notes,
        "row_count": len(rows), "price_tuple_bytes": len(_encode(rows)),
        "price_tuple_sha256": _fingerprint(rows), "price_with_timeout_sha256": _fingerprint(timed),
        "target_sha256": _fingerprint([method, url]), "resource_sha256": _fingerprint(resource),
        "schemas_sha256": _fingerprint(schemas) if schemas else None,
        "header_object_sha256": _fingerprint(header), "decoded_header_sha256": _hash(raw),
        "body_bytes": len(body), "body_sha256": _hash(body),
    }


def compare(before, after):
    """Classify observations, never approve an order. Do not publish private digests."""
    answer = dict(contract="agent-guild/offer-observation/v1", authorizes_payment=False,
                  authorizes_replay=False, verifies_delivery=False)
    try:
        seen = []
        for data in (before, after):
            _need(type(data) is dict and set(data) == {
                "method", "url", "status", "payment_required", "body"})
            seen.append(observe(**data))
    except Unsupported as exc:
        return dict(answer, state="insufficient_evidence", error=str(exc))
    left, right = seen
    changed = [k for k in ("target", "price_tuple", "price_with_timeout", "resource", "schemas",
                            "header_object", "decoded_header", "body")
               if left[k + "_sha256"] != right[k + "_sha256"]]
    if left["body_version"] != right["body_version"]:
        changed.append("body_version")
    if left["sources"] or right["sources"]:
        state = "inspect_sources"
    elif changed:
        state = "inspect_changes"
    else:
        state = "same_observations"
    return dict(answer, state=state, changed=changed, before=left, after=right)


def _wire(doc):
    _need(type(doc) is dict and "body_utf8" in doc and "body" not in doc)
    text = doc.pop("body_utf8")
    _need(type(text) is str)
    return dict(doc, body=text.encode("utf-8"))


def main():
    try:
        raw = sys.stdin.buffer.read(1572865)
        _need(len(raw) <= 1572864, "oversize")
        doc = _object(raw)
        _need(set(doc) == {"before", "after"})
        result = compare(_wire(doc["before"]), _wire(doc["after"]))
    except Unsupported as exc:
        result = dict(contract="agent-guild/offer-observation/v1", state="insufficient_evidence",
                      error=str(exc), authorizes_payment=False, authorizes_replay=False,
                      verifies_delivery=False)
    print(json.dumps(result, sort_keys=True))
    return int(result["state"] == "insufficient_evidence")


if __name__ == "__main__":
    sys.exit(main())
