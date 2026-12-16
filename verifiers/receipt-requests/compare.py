"""Rebuild two synthetic RFC 9421 signature bases. Offline test vectors only."""
import base64
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

VECTORS = Path(__file__).with_name("vectors.json")
CREATED = 1797292800
EXPIRES = CREATED + 180
KID = "demo-issuer"
NONCE = "fixture-29"
PIN = "bFUsgG7GK0u9oTzt4A/awtPVXQeKHBzRtf3LB4dvE0s="
RESPONSE = ('"@status"', '"content-type"', '"content-digest"',
            '"example-call-id"', '"example-event"')
REQUEST = ('"@method";req', '"@target-uri";req', '"accept";req',
           '"accept-encoding";req', '"content-type";req', '"content-digest";req')


def require(ok):
    if not ok:
        raise ValueError("unsupported fixture")


def encode(data):
    return base64.b64encode(data).decode("ascii")


def decode(value):
    data = base64.b64decode(value, validate=True)
    require(encode(data) == value)
    return data


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def load():
    return json.loads(VECTORS.read_bytes(), object_pairs_hook=unique)


def content_digest(text):
    return "sha-256=:" + encode(sha256(text.encode("utf8")).digest()) + ":"


def fields(row, request=False):
    # Exact, single-occurrence field values in the retained identity-encoded
    # transcript. No URL parsing, query sorting, JSON rewriting or decompression.
    names = ("@method", "@target-uri", "accept", "accept-encoding", "content-type") \
        if request else ("@status", "content-type", "example-call-id", "example-event")
    require(set(row) == set(names) | {"body"})
    for name in names:
        require(isinstance(row[name], str) and re.fullmatch(r"[!-~]{1,256}", row[name]))
    require(row["content-type"] == "application/json")
    if request:
        require(row["@target-uri"].startswith("https://seller.example/"))
        require(row["accept-encoding"] == "identity")
    require(isinstance(row["body"], str) and len(row["body"]) <= 512)
    values = dict(row, **{"content-digest": content_digest(row["body"])})
    components = REQUEST if request else RESPONSE
    return [(key, values[key.split('"')[1]]) for key in components]


def parameters(related):
    components = RESPONSE + (REQUEST if related else ())
    return ("(" + " ".join(components) + ")"
            + f';created={CREATED};expires={EXPIRES};nonce="{NONCE}"'
            + f';keyid="{KID}";alg="ed25519"')


def signature_base(response, request=None):
    lines = fields(response)
    if request is not None:
        lines += fields(request, request=True)
    lines.append(('"@signature-params"', parameters(request is not None)))
    return "\n".join(f"{k}: {v}" for k, v in lines).encode("ascii")


def check(doc, label, candidate, *, as_of):
    """Profile and key are independent pins. Every outcome withholds payment."""
    def answer(outcome):
        return dict(result=outcome, authorizes_payment=False, authorizes_replay=False,
                    proves_settlement=False, proves_delivery=False)

    if type(as_of) is not int or not CREATED <= as_of < EXPIRES:
        return answer("hold_time")
    try:
        require(label in ("summary", "bound"))
        require(doc["public_key"] == PIN)
        related = label == "bound"
        if related and candidate is None:
            return answer("hold_missing_request")
        digests = doc["content_digest"]
        require(digests["response"] == content_digest(doc["response"]["body"]))
        if related:
            require(digests["request"] == content_digest(candidate["body"]))
        pair = doc["proofs"][label]
        require(pair["signature_input"] == label + "=" + parameters(related))
        header = pair["signature"]
        require(header.startswith(label + "=:") and header.endswith(":"))
        signature = decode(header[len(label) + 2:-1])
        message = signature_base(doc["response"], candidate if related else None)
        Ed25519PublicKey.from_public_bytes(decode(PIN)).verify(signature, message)
    except (TypeError, KeyError, AttributeError, InvalidSignature, ValueError):
        return answer("hold_mismatch")
    return answer("request_matches" if related else "hold_response_only")


def replay(doc):
    return {
        label: {which: check(doc, label, request, as_of=CREATED + 1)["result"]
                for which, request in [("A", doc["requests"]["A"]),
                                       ("B", doc["requests"]["B"]), ("missing", None)]}
        for label in ["summary", "bound"]}


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("offline demonstration, no input arguments")
    print(json.dumps(replay(load()), indent=2))
