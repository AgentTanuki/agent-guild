"""Generate only the public example. The fixed demonstration seed is public."""
from hashlib import sha256
import json
import sys
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from compare import VECTORS, CREATED, PIN, encode, content_digest, parameters, signature_base


def make():
    signer = Ed25519PrivateKey.from_private_bytes(
        sha256(b"Agent Guild published example only 20261216").digest())
    assert encode(signer.public_key().public_bytes_raw()) == PIN
    requests = {}
    for name, query in (("A", "item=x&item=y"), ("B", "item=y&item=x")):
        requests[name] = {
            "@method": "POST",
            "@target-uri": "https://seller.example/report?" + query,
            "accept": "application/json",
            "accept-encoding": "identity",
            "content-type": "application/json",
            "body": '{"units":"ms"}\n',
        }
    response = {
        "@status": "200",
        "content-type": "application/json",
        "example-call-id": "demo-17",
        "example-event": "demo-chain:demo-tx:7",
        "body": '{"ok":true}\n',
    }
    out = dict(synthetic=True, public_key=PIN, as_of=CREATED + 1, requests=requests,
               response=response,
               content_digest=dict(request=content_digest(requests["A"]["body"]),
                                   response=content_digest(response["body"])),
               proofs={})
    for label, related in [("summary", False), ("bound", True)]:
        message = signature_base(response, requests["A"] if related else None)
        out["proofs"][label] = {
            "signature_input": label + "=" + parameters(related),
            "signature": label + "=:" + encode(signer.sign(message)) + ":",
            "signature_base_sha256": sha256(message).hexdigest(),
            "signature_base": message.decode("ascii"),
        }
    return json.dumps(out, indent=2, ensure_ascii=True) + "\n"


if __name__ == "__main__":
    doc = make()
    if sys.argv[1:] == ["--create"]:
        with VECTORS.open("x", encoding="ascii") as f:
            f.write(doc)
    elif len(sys.argv) != 1 or doc.encode("ascii") != VECTORS.read_bytes():
        raise SystemExit("fixture mismatch")
    print(sha256(doc.encode("ascii")).hexdigest())
