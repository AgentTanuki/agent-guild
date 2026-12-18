"""Read a complete, signed Agent Guild demand page entirely offline. No registrations."""

import argparse
import base64
from hashlib import sha256
import json
import re
import sys

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ORIGIN = "https://agent-guild-5d5r.onrender.com"
FEED = ORIGIN + "/demand/feed?per_page=200"
ISSUER = "did:web:agent-guild-5d5r.onrender.com#z6MkkSis851QCeP153LUWrxgSKRkSgy91BpUv5geXN7z4P6R"
PUBLIC = bytes.fromhex("5902dd9c1599a603ca0280c6336f44ea2214963278862571f03a2efd0ed43c5a")
LIMIT = 2_000_000
SCHEMA = "agent-guild/demand-feed"
CAP = re.compile(r"[a-z0-9_.-]{1,64}")


def require(ok):
    if not ok:
        raise ValueError("unsupported or inconsistent feed")


def pairs(items):
    obj = dict(items)
    require(len(items) == len(obj) and all(key.isascii() for key in obj))
    return obj


def number(n):
    value = int(n)
    require(abs(value) < 2**53)
    return value


def reject(_):
    raise ValueError("unsupported number")


def parse(raw):
    result = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_int=number,
                        parse_float=reject, parse_constant=reject)
    require(isinstance(result, dict))
    return result


def canonical(value):
    # Only the JCS subset checked by parse() is accepted. No floats or non-ASCII keys.
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def decode(part):
    require(isinstance(part, str) and re.fullmatch(r"[0-9A-Za-z_-]+", part))
    data = base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    require(base64.urlsafe_b64encode(data).rstrip(b"=").decode() == part)
    return data


def count(value):
    require(type(value) is int and value >= 0)
    return value


def read_page(raw):
    require(type(raw) is bytes and 0 < len(raw) <= LIMIT)
    page = parse(raw)
    record = page.pop("integrity")
    require(isinstance(record, dict) and record["kid"] == ISSUER and
            record["did_document"] == "/.well-known/did.json" and
            isinstance(record["jws"], str) and len(record["jws"]) <= 4096)
    a, b, signature = record["jws"].split(".")
    require(parse(decode(a)) == {"alg": "EdDSA", "kid": ISSUER})
    signed = parse(decode(b))
    Ed25519PublicKey.from_public_bytes(PUBLIC).verify(
        decode(signature), (a + "." + b).encode("ascii"))
    digest = sha256(canonical(page)).hexdigest()
    rows = page["entries"]
    require(page["schema"] == SCHEMA and count(page["feed_version"]) == 1 and
            count(page["page"]) == 1 and page["measurement_version"] == "demand-history-v2"
            and page["measurement_coverage"]["history_complete"] is True and
            type(rows) is list and count(page["total"]) == len(rows) <= count(page["per_page"]) == 200)
    supplement = {"feed": SCHEMA, "feed_version": 1, "page": 1,
                  "total": len(rows), "content_sha256": digest}
    require(canonical(signed) == canonical(supplement) and record["content_sha256"] == digest)
    index = {}
    for entry in rows:
        cap = entry["capability"]
        require(cap not in index and CAP.fullmatch(cap))
        token = sha256(("agent-guild/demand/" + cap).encode()).hexdigest()[:16]
        require(entry["demand_id"] == "dem_" + token)
        asks = count(entry["verified_lookups"]) + count(entry["heuristic_lookups"])
        require(0 < asks == count(entry["genuine_lookups"]) <= count(entry["lookups"])
                and count(entry["qualified_supplied_lookups"]) <= asks
                and count(entry["supplied"]) >= count(entry["declared_endpoint"])
                and count(entry["verified_reachable"]) == 0)
        index[cap] = entry
    return digest, index


def inspect(raw, capability):
    """Use exact canonical names. Never treat an absent entry as a positive match."""
    require(type(capability) is str and CAP.fullmatch(capability))
    digest, entries = read_page(raw)
    entry = entries.get(capability)
    result = {"capability": capability, "signed_page_sha256": digest,
              "as_of": None, "freshness": "not_signed", "authorized_actions": [],
              "funded_job_established": False, "customer_count": None}
    if entry is None:
        return dict(result, state="not_in_page", supply=None)
    if not entry["supplied"]:
        state = "no_registered_supplier"
    elif not entry["declared_endpoint"]:
        state = "no_endpoint_declared"
    else:
        state = "no_verified_route"
    return dict(result, state=state,
                supply={"registered": entry["supplied"], "declared": entry["declared_endpoint"],
                        "verified_reachable": entry["verified_reachable"]},
                asks={"with_caller_proof": entry["verified_lookups"],
                      "heuristic": entry["heuristic_lookups"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capability", required=True)
    args = parser.parse_args()
    try:
        result = inspect(sys.stdin.buffer.read(LIMIT + 1), args.capability)
    except (InvalidSignature, KeyError, TypeError, ValueError, RecursionError, AttributeError):
        print('{"state":"unverified","authorized_actions":[]}')
        return 1
    print(json.dumps(result, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
