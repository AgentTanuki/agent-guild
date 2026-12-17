"""Fictional, local, reproducible controls for a whole-second receipt review."""
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sdk import agentguild_public_window as window

CLOCK = 1_800_000_000
USDC = window.direct.USDC.lower()


def label(n):
    return "0x" + f"{n:064x}"


def party(n):
    return "0x" + f"{n:040x}"


def saved():
    return dict(payer=party(1001), payee=party(1002), nonce=label(77), amount_atomic="5000")


def sample(*, mode="paid", silent=True, repeat=False):
    """Fiction only. Build two consistent worlds to illustrate the trust boundary."""
    outcome = [USDC, [window.direct.USED, label(1001), label(77)], "0x"]
    transfer = [USDC, [window.direct.TRANSFER, label(1001), label(1002)], label(5000)]
    options = {
        "paid": [outcome, transfer],
        "canceled": [[USDC, [window.direct.CANCELED, label(1001), label(77)], "0x"]],
        "routed": [outcome, transfer, transfer],
        "none": [],
    }
    blocks = []
    for i in range(5):
        # The first transaction in the middle block emits six unrelated events.
        prior = [[party(2001), [label(51)], label(j)] for j in range(6)] if i == 2 else []
        rows = [[label(101 + 20 * i), 126, 1, 30000, prior, 31 + i, 1]]
        if i == 2 or (repeat and i == 4):
            if silent:
                rows.append([label(102 + 20 * i), 0, 1, 51000, []])
            rows.append([label(103 + 20 * i), 2, 1, 89000, options[mode]])
        blocks.append(rows)
    return assemble(blocks)


def assemble(blocks):
    parent = label(400)
    groups, headers = [], []
    for i, (rows, n) in enumerate(zip(blocks, window._heights(CLOCK))):
        bloom, envelopes = 0, []
        for row in rows:
            payload, bits = window._encode(row)
            envelopes.append(payload)
            bloom |= bits
        root = "0x" + window._root(envelopes).hex()
        # Placeholder identifiers for a fictional ledger. No header consensus here.
        txs = [row[0] for row in rows]
        ident = "0x" + sha256(window._dump([n, parent, root, txs])).hexdigest()
        headers.append(dict(number=hex(n), hash=ident, parentHash=parent, receiptsRoot=root,
                            timestamp=hex(CLOCK), timestampMs=hex(CLOCK * 1000 + 200 * i),
                            transactions=txs, logsBloom=f"0x{bloom:0512x}",
                            gasUsed=hex(rows[-1][3] if rows else 0)))
        parent = ident
        groups.append([ident if rows else None, rows])
    trusted = window.make_anchors("0x2105", CLOCK, headers, headers[-1])
    packet = window._dump(dict(schema=window.FORMAT, second=CLOCK, blocks=groups))
    return trusted, packet


def review(values, *, attempts=None):
    return window.recover(*values, second=CLOCK, attempts=[saved()] if attempts is None else attempts)


def example():
    trusted, packet = sample()
    reduced, shorter = sample(silent=False)
    original = review((trusted, packet), attempts=[saved() for _ in range(8)])
    altered = json.loads(packet)
    # Leave the transaction list, log index, amount, transaction and counts fixed.
    # One silent receipt says failure. Only the receipt root catches that change.
    altered["blocks"][2][1][1][2] = 0
    first = original["results"][0]
    return dict(
        example=True, fee_atomic="0", decision=original["decision"],
        workers=len(original["results"]), unique_transfers=original["unique_transfers"],
        original_transaction_position=json.loads(trusted)["blocks"][2]["transactions"].index(first["transaction"]),
        after_omission_position=json.loads(reduced)["blocks"][2]["transactions"].index(first["transaction"]),
        transfer_index=first["transfer_log_index"], packet_sha256=original["packet_sha256"],
        headers_sha256=original["header_sha256"],
        original_status=first["status"],
        omit_silent_receipt=review((trusted, shorter))["status"],
        flip_silent_status=review((trusted, window._dump(altered)))["status"],
        switch_both_inputs=review((reduced, shorter))["results"][0]["status"],
        trust_limit="Replacing the trusted headers and transaction list as well can make a different history pass.",
        authorized_actions=original["authorized_actions"],
    )


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
