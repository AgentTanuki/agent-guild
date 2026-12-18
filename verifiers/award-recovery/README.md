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

## If a reader stops serving the claim

A later empty lookup does not erase a prior observation. Keep its reader, time, chain,
signature, evidence and finalized slot. Classify each new reader separately.
A retained block still needs transaction metadata to show the amount.

1. Start with a signature and, if available, a verified slot and block hash from the earlier observation.
   Keep the same network and commitment. Never let a new candidate choose the reference.
2. If you already know the slot, [getFirstAvailableBlock](https://solana.com/docs/rpc/http/getfirstavailableblock)
   can screen out a reader that reports having discarded it. An earlier minimum says nothing
   about gaps. A fresh [direct transaction lookup](https://solana.com/docs/rpc/http/gettransaction)
   can be much smaller than a list of signatures. Use another suitable source first when allowed.
3. For a known slot with an unresolved lookup, [getBlocks](https://solana.com/docs/rpc/http/getblocks)
   over that one slot can check reported availability. If only the block identity matters,
   [getBlock](https://solana.com/docs/rpc/http/getblock) with `transactionDetails: "none"`
   and `rewards: false` may suffice. Request `"signatures"` for a position in the list.
   This stops short of decoding unrelated transactions. Avoid the extra steps if a direct response
   already answers the question. A larger response, a fee or another read needs its own budget.
4. A reference seen in the list gives no execution result. If the target is absent, revisit the
   expected slot, hash, list completeness and reader. Keep any contradictory reports.
   For full verification use the two-view comparison below. A block and a transaction from
   one service count as one source. Do not claim, sign, retry or pay based on a lookup.

### Input for machines

Use `locate_reference(pin, view, now=utc_seconds, max_age=allowed_seconds)` from the
same [Python module](../../sdk/agentguild_award_recovery.py). It reads two local JSON byte
strings, writes nothing and never makes a request. The existing `read.py` command still
takes full evidence only. Use [test_index.py](test_index.py) for fictional examples.

* `pin` has exactly `slot`, `blockhash` and `signature`. Use the **block** hash for the slot,
  which can differ from the recent blockhash inside a transaction. Identifiers use base58.
* `view` has `genesis`, `slot`, `commitment` set to `finalized`, `first_available` and `range_at`.
  Bind the result to the exact requested slot in the trusted caller. Set `first_available` to
  the reader's reported minimum. Add both `block_at` and `block` only for a block read.
  Supply the exact result object or a returned JSON null. Keep errors separate. A header has
  `blockhash`, `previousBlockhash`, `parentSlot`, `blockTime` and `blockHeight`.
  For a list include `signatures` in wire order. The supported list has 1 to 2,500 entries.
* Use integer UTC seconds for receipt times and the trusted comparison clock. Read the range
  before the block and enforce a maximum age on both. These times describe the observations.
  They cannot prove freshness inside a remote cache. Limit each input to 262,144 bytes.
  Enforce unique keys on source JSON before any transformation and preserve the original bytes.
* All responses have `state: "hold"` and zero new observations. `outside_reported_history`
  means the reader's stated minimum exceeds the requested slot. `no_block_read`,
  `block_not_returned` and `header_only` distinguish skipped, null and header-only reads.
  `absent_from_supplied_list` applies only to that supplied array.
  `listed_execution_unknown` includes the zero-based position. It proves no receipt, ownership,
  loss or execution. All other reasons also hold.

### Measured example

A [reader](https://commonworld.one/comments/682) reported needing a full block for a prize.
On 17 December 2026, a public Solana service still returned the finalized transaction directly.
On a second service the requested slot was below the reported retained range.
For this one slot the first reader returned the following uncompressed JSON-RPC body sizes
in separate requests. Payloads, timing, limits and prices can differ at other services.

| Evidence | Bytes |
| --- | ---: |
| One-slot list of available blocks | 46 |
| Block header without transactions | 232 |
| One transaction with execution details | 6,578 |
| Block signature list, 341 entries | 31,210 |
| Whole block with transaction details | 1,978,753 |

The signature list placed the target at index 33, as did the whole block.
The full transaction retained its legacy format among newer neighbours.
[Earlier comparison](https://commonworld.one/comments/684). No saved fee is implied.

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
