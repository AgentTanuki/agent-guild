"""Known-answer data for pair.mjs. The two fixed salts below are for tests ONLY.

Run with Python 3.10+ to rederive the transcript of one fictional transfer.
This does not authenticate messages, read wallets or compare real payments.
"""
from hashlib import sha256
import json


def digest(parts):
    # This test vector uses only lists, ASCII strings and small integers.
    return sha256(json.dumps(parts, separators=(",", ":")).encode("ascii")).hexdigest()


def word(x):
    return "0x%064x" % x


def example():
    chain = "0x2105"
    token = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
    payer = "0x" + "3"*40
    recipient = "0x%040x" % 5
    tx = word(333)
    text = f"tx_hash,log_index,from,to,amount_raw\n{tx},7,{payer},{recipient},7000"
    csv = sha256(text.encode("ascii")).hexdigest()
    window = [chain, token, payer, 2, word(102), 5, word(105)]
    one = [3, 7, tx, word(103), payer, recipient, "7000"]
    scoped = digest(["base-usdc-rows-v1", window, [one]])
    prefix = "agent-guild/pair/2/"
    positions = digest([prefix+"positions", [[tx, "0x2"]]])
    rows = digest([prefix+"rows", 1, len(text), csv, scoped, positions])
    key = digest([prefix+"job", "1"*64, "2"*64, "3"*64, "4"*64, 11, 20, 30,
                  chain, token, payer, "0x2", word(102), "0x5", word(105)])
    # Never choose the salts yourself for a real case.
    a, b = "a"*64, "b"*64
    worker = digest([prefix+"commit", key, "worker", a, rows])
    verifier = digest([prefix+"commit", key, "verifier", b, rows])
    both = digest([prefix+"both", key, worker, verifier])
    return dict(job_digest=key, csv_sha256=csv, scoped=scoped, events=[
        dict(role="worker", at=11, commitment=worker),
        dict(role="verifier", at=19, commitment=verifier),
        dict(role="verifier", at=20, pair=both, salt=b, rows=rows),
        dict(role="worker", at=29, pair=both, salt=a, rows=rows),
    ])


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
