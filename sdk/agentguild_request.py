"""Keep a private fingerprint of one finalized, identity-encoded HTTP request.

For cooperating agents using the six fields below. Python 3.10+, stdlib.
Use before handoff. Store the pin under the original operation in a trusted
journal. Keep the actual signed components privately for later verification.
This module neither parses URLs nor authenticates the request or its sender.
"""
from hashlib import sha256
from hmac import compare_digest
import re


_DOMAIN = b"agent-guild/http-request/v1\n"


class Hold(ValueError):
    """Do not infer permission to repeat, sign or send anything."""


def request_pin(*, method, target_uri, accept, accept_encoding, content_type, body):
    """Return 32 private bytes. Never pass reconstructed or normalized fields.

    The caller enforces the request profile. All values must be final bytes.
    Supply exactly one of each listed header. Stop if other inputs can affect
    the operation. This checks representation limits, not target safety.
    """
    values = method, target_uri, accept, accept_encoding, content_type
    if (any(type(x) is not bytes or not 1 <= len(x) <= 8192
            or not re.fullmatch(rb"[!-~]+", x) for x in values)
            or type(body) is not bytes or accept_encoding != b"identity"
            or not re.fullmatch(rb"[A-Z]+", method)
            or not re.fullmatch(rb"https://[^/?#@\\]+/[^#\\]*", target_uri)):
        raise Hold("unsupported request components")
    h = sha256(_DOMAIN)
    for value in (*values, body):
        h.update(sha256(value).digest())
    return h.digest()


def check_request(stored, **components):
    """Raise Hold if absent or changed. Success only establishes equality."""
    if type(stored) is not bytes or len(stored) != 32:
        raise Hold("missing independent request pin")
    try:
        candidate = request_pin(**components)
    except TypeError:
        raise Hold("incomplete or extra components") from None
    if not compare_digest(stored, candidate):
        raise Hold("request changed")
