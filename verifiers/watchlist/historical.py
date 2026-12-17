"""Reproduce two historical quotes per route using only the seller's public JWS."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from sdk.agentguild_buyer import _decode, _read, _need, _key, _instant, ORIGIN, USDC, NETWORK

ISSUER = "did:key:z6MkkSis851QCeP153LUWrxgSKRkSgy91BpUv5geXN7z4P6R"
PAYEE = "0xaa4E3ba0Eb5f564cAb54dDC08f5BaAfb3D4cA8E5"
PATH = Path(__file__).with_name("historical-offers.json")


def compare(raw, issuer):
    doc = _read(raw)
    _need(doc["issuer"] == issuer and doc["artifact"] == "public_expired_seller_quotes")
    key = Ed25519PublicKey.from_public_bytes(_key(issuer))
    groups = {"signed": [], "basic": []}
    signatures = set()
    for row in doc["samples"]:
        role = row["route"]
        date = _instant(row["observed_at"])
        jws = row["seller_offer_jws"]
        _need(jws not in signatures)
        signatures.add(jws)
        a, b, c = jws.split(".")
        kid = "did:web:agent-guild-5d5r.onrender.com#" + issuer[8:]
        _need(_read(_decode(a, url=True)) == {"alg": "EdDSA", "kid": kid})
        key.verify(_decode(c, url=True), (a + "." + b).encode("ascii"))
        d = _read(_decode(b, url=True))
        url, end, payee, amount = (d[k] for k in ("resourceUrl", "validUntil", "payTo", "amount"))
        if role == "signed":
            _need(re.fullmatch(re.escape(ORIGIN + "/flags/evidence?version=we1_") + "[0-9a-f]{64}", url))
        else:
            _need(role == "basic" and url == ORIGIN + "/flags?min_suspicion=0.4")
        _need(type(end) is int and 0 < end - date.timestamp() <= 301 and
              end < datetime(2026,12,17,12,15,tzinfo=timezone.utc).timestamp())
        _need(type(d["version"]) is int and re.fullmatch("0x[0-9a-fA-F]{40}", payee)
              and re.fullmatch("[1-9][0-9]{0,15}", amount))
        _need(d == dict(version=1, resourceUrl=url, scheme="exact", network=NETWORK,
                        asset=USDC, amount=amount, payTo=payee, validUntil=end))
        groups[role].append((date, url, payee, int(amount)))
    report = {}
    for role, rows in groups.items():
        early, late = sorted(rows)
        _need(early[0] < late[0] and early[1] == late[1])
        report[role] = dict(observed=[r[0].isoformat() for r in (early, late)],
                            same_payee=early[2].lower() == late[2].lower(),
                            matches_pinned_payee=all(r[2].lower() == PAYEE.lower() for r in rows),
                            atomic_usdc=[early[3], late[3]])
    return dict(historical=report, continuous_history=False, authorizes_payment=False,
                authorizes_replay=False)


if __name__ == "__main__":
    print(json.dumps(compare(PATH.read_bytes(), ISSUER), sort_keys=True))
