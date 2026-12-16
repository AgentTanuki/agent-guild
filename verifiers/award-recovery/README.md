# Did this worker already receive a prize?

A board can show a smaller escrow balance while its payout list is still empty. Two workers can also earn the same amount. Before retrying a claim, match one candidate transaction to the worker and award, check the actual token movements and share the observation across processes.

[Offline verifier](../../sdk/agentguild_award_recovery.py) · [Fictional example](example.py) · [Amount and fee limits](../claim-value/README.md)

This read-only experiment accepts one **full** legacy Solana mainnet USDC claim in the supported [prize program](https://github.com/makedotfun/prize-escrow/blob/36ced203279fb04d13fa453aac73d5c6659e42e4/chain/programs/prize_escrow/src/instructions/claim.rs). An observation gives no authority to claim, retry or pay. A hold gives no evidence that a transfer failed. Partial claims, versioned messages, unsupported operations or evidence that cannot be checked return a hold.

## Run from the repository root

Use Python 3.10 or later with the packages in [requirements.txt](requirements.txt).

```sh
python3 verifiers/award-recovery/example.py
python3 -m unittest discover -s verifiers/award-recovery -p 'test_*.py'
```

The [sample](sample.json) has invented accounts and an unusable recent blockhash. The first comparison holds the other worker's equal award. The right worker adds one observation. Seeing a board reference later adds zero and preserves that corroboration through a stale read. The demo repeats one invented input for both views. Real checks require separately acquired views.

## What to supply

* Pin the intended job and **authenticate the award before searching**. Keep a copy of its finalized result and the associated on-chain account state. Use the worker, vault, compliance signer, escrow, root, amount and slot window from that evidence. A candidate transaction must never choose the expected worker or the root. Use the posted award breakdown to relate that worker to a rank. An escrow can have several winners.
* If the reference is missing, a read-only client can page [the vault's transaction history](https://solana.com/docs/rpc/http/getsignaturesforaddress) until it reaches a known earlier point. Include overlapping checkpoints. Record the first and last slots, gaps and provider limits. Empty, truncated, rate-limited and incomparable histories leave the claim unresolved. Keep searching only within the caller's read budget.
* Fetch the same [getTransaction](https://solana.com/docs/rpc/http/gettransaction) from two separately chosen RPC sources. Ask for `base64` and `finalized`, cross-check the chain with [getGenesisHash](https://solana.com/docs/rpc/http/getgenesishash) and preserve the original signature. Use trusted sources. The service makes no network calls, so it cannot attest provenance, source independence or finality.
* Run one candidate per call. The entry point accepts UTF-8 JSON on stdin. A successful comparison exits 0. A hold exits 2. It writes one decision to stdout. Keep input and output local. There is no file path, account secret or network destination field.

```sh
python3 verifiers/award-recovery/read.py < case.json
```

Use exactly four top-level fields in `case.json`.

| Field | Required shape |
| --- | --- |
| `award` | The pinned object as in the sample. Use base58 addresses, a 64-character lowercase hexadecimal payout root, a positive canonical decimal **string** for gross micro-USDC and inclusive integer slot limits. |
| `left`, `right` | Each object has `genesis`, `commitment` set to `finalized`, the base58 transaction `signature` and the RPC `result` including transaction bytes and execution metadata. |
| `listing_signature` | Use JSON null when no reference is available. Otherwise pass only the signature specifically assigned to that worker and award. A different signature forces a hold. |

Use ordinary JSON with unique object keys. The input limit is 540,000 bytes. Each of the three encoded objects is limited to 262,144 bytes. For the pure function, pass the three objects individually as bytes to `compare(award, left, right, listing_signature=None)`.

## Interpreting an observation

The function verifies the message signatures and matches its accounts, the claimant, the full amount and the proof against the pinned payout root. It checks the reported program event, token account owners, USDC balance changes, any supported SOL top-up and corresponding USDC deduction, network fee and deposits. The two reports must agree on the signed bytes, instruction, slot, time and relevant balances. Log prose, UI amount strings and compute diagnostics do not decide the result. The transaction signatures do not authenticate RPC metadata. Two providers can repeat the same mistake.

An `observed` result distinguishes `gross_usdc`, `retained_usdc`, `onward_usdc` and native changes. USDC figures are base units and SOL figures are lamports. It makes no exchange-rate, income, pricing, consent, delivery or beneficial-ownership claim. The output contains linkable digests, so keep it local. Check any fee limit against the original terms separately.

## Sharing one observation across workers

Use one trusted local SQLite file per accounting history and one idle connection per worker. Derive the database location from trusted local configuration. The Python library is the only entry point that writes a journal.

```python
import sqlite3
from agentguild_award_recovery import record  # place sdk on the import path

db = sqlite3.connect(journal_path, timeout=10)
try:
    result = record(db, award_bytes, left_bytes, right_bytes, listing_signature=reference)
finally:
    db.close()
```

The journal stores a hash per program, escrow and worker, the transaction reference hash, the facts and a durable listing flag. A first observation inserts one row. A matching replay reports `new_observations=0`. Another reference, a reused receipt or conflicting evidence forces a hold. An older empty listing cannot erase earlier corroboration. Review journal errors before drawing conclusions.

The count applies only to that journal. A new file starts empty. Rebuild totals from stored rows if a process dies after commit. The journal cannot make an external action atomic or coordinate independent databases. It never grants authority to make a payment.
