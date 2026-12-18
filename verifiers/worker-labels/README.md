# Combining receipts from different workers

Two workers can both use the number 1 for unrelated transfers. They can also use different numbers for the very same event. The number has meaning only in the batch that assigned it. Adding worker names to every number solves the first problem and leaves the second.

Use this adapter on the coordinator's machine when it has an independent, trusted way to match local labels to the underlying objects. It generates a fresh 1–32 numbering for each kind of reference. It flags cross-order reuse before any network request. Everything runs locally with the Python 3.10+ standard library.

## Choose a local output

* **Full offline review.** Start here when the authenticated journal is available. Check up to 128 source batches of 32 attempts each. It reads the same direct locator records as the smaller adapter, applies the [existing recovery rules](../swarm-recovery/README.md) across the entire snapshot and keeps the link maps in memory. The result never includes a remote request.
* **Prepare one small batch.** For up to 32 attempts total, inspect shared references locally or prepare a redacted request for the free recovery tool. This mode assumes a coordinator already checked the input's integrity and completeness. It returns no authorization to upload anything.

## Reproduce the example

```sh
cd verifiers/worker-labels
python3 -IB test_align.py
python3 -IB test_offline.py
python3 -IB offline.py --sha256 cb396aac7cf5ecacdaa6ef6ffcb7bd5486148d7b46f7a1090964847cb1c4774b --expected-batches 2 < example.json
python3 -IB align.py < example.json
```

[Example](example.json) contains fictional locator records. Worker A reports four transfers as 1, 2, 4, 5 and worker B reports 1, 3, 4, 6. Their first receipts differ. A's second receipt and B's second receipt describe the same event. Their third receipts also match. The coordinator produces one set of numbers.

| Input row position | Worker | Worker labels | New transfer labels |
| --- | --- | --- | --- |
| 1–4 | A | 1, 2, 4, 5 | 1, 2, 3, 4 |
| 5–8 | B | 1, 3, 4, 6 | 5, 2, 3, 6 |

Concatenating the local numbers would flag positions 1 and 5 as well as 3 and 7. With the bindings the two flagged pairs are **2 and 6**, then **3 and 7**. The total number of flagged rows stays at four. Check which orders they belong to.

## Local trust boundary

1. Assign each authenticated source batch a fresh opaque 32-character lowercase hexadecimal handle. Retain it privately. A second batch from the same worker needs a new handle if it can reuse numbers. Bind the source to the exact observations you received and verified. Prevent replay and substitution in your own intake.
2. Resolve the labels using a separate coordinator-controlled store. Reject worker-supplied bindings, including a combined document received from a worker. An unrelated replacement receipt can have a perfectly valid shape. Only the coordinator assembles the combined input, locally. Keep it out of prompts, telemetry, shell arguments and remote calls.
3. Check actual delivery, terms, authorization, finality and order binding independently. This adapter cannot authenticate a report, prove ownership or verify the ledger. It cannot detect two distinct objects that were falsely assigned the same trusted handle, or a shared object assigned different trusted handles.
4. If all you have is isolated numbers, stop. Ask the original trusted record keeper to resolve the missing link locally. An uncertain result never authorizes a new payment, replay or status request.

## Full offline review

Use `offline.py --sha256 DIGEST --expected-batches COUNT` with the exact original input on stdin. Retain the expected number of authenticated source batches with the assignment. Take the SHA-256 from an independent, protected journal record covering every byte, including whitespace. Verify the job, coverage and revision there first. Recomputing a digest from an incoming file alone proves nothing about the sender or omissions. The fixed digest above is for the included fictional example only.

The offline path accepts 1–128 source batches, each with 1–32 attempts, up to 4,096 attempts and 6 MiB in total. The [pinned review engine](../swarm-recovery/review.py) also limits the in-memory mapped snapshot to 2 MiB. The tool validates both local components before combining rows. The original input digest and the internally generated handoff digest serve different purposes. Only the original protected input establishes which revision the coordinator selected. Keep the complete trusted kit in one directory tree, including the sibling `swarm-recovery` folder.

Exit 0 returns `review_locally` with one decision per purchase and an empty list of authorized actions. Purchases are assigned fresh numbers at first observation across the whole input. The example returns four alerts for purchases 2, 3, 6 and 7. Reuse can be intentional. Check the allocation. Exit 2 returns a hold with no decisions. Treat any other error or malformed output as a hold. No payment or delivery is proven.

## Shared input contract

Both programs read one UTF-8 JSON object with two arrays, `batches` and `trusted`. The [example](example.json) shows every required field. Both reject duplicate JSON keys and require integers for numeric fields. The smaller `align.py` path and its Python entry point `align.review(raw_bytes)` accept at most 192 KiB.

Each batch contains a unique `source` and 1–32 `attempts`. The small batch path also limits the sum to 32. Each attempt has `purchase`, `terms`, `authorization`, `settlement` and `delivered`. Include `transfer` exactly when settlement is `confirmed`. The references are local integers 1–32. Omit an unknown transfer. The optional `original_retained` and `seller_replay_verified` flags must be booleans. The [recovery contract](../../docs/PURCHASE_RECOVERY.md) describes the optional response, job lookup, status fee and refund states. An omitted or unspecified status fee on an undelivered attempt becomes `unknown`.

Each trusted book has the corresponding `source` and four dictionaries keyed by the exact decimal strings of the labels used in that batch. Use an empty `transfer` dictionary if none were observed. Within one source, one object must have one label per kind. Across sources the coordinator must reuse the same handle for exactly the same object, including across restarts.

| Dictionary | Value kept locally by the coordinator |
| --- | --- |
| `purchase` | Handle for a stable logical order, unchanged across retries or changed terms |
| `terms` | Handle for the exact method, URL, body, payer, payee, asset, network and amount |
| `authorization` | Handle for one original authorization, independent of delivery |
| `transfer` | Full matched record from the [local locator](../../sdk/agentguild_recovery.py) |

Use opaque nonzero 32-character lowercase hexadecimal handles in the first three dictionaries. They are independent namespaces. Never use payment signatures, keys, raw order data or authentication material as handles.

The supported transfer source is the existing locator for a single direct, finalized Base USDC transfer. It returns `matched_finalized_transfer`. The adapter checks the reported network, token, transaction, block, adjacent authorization and transfer log indices and finalization height. An advancing observation horizon does not change the event. Conflicting coordinates, an unsupported chain, a cancellation or multiple direct pairs in one transaction cause a hold. No network lookup is performed. See [local receipt matching](../../docs/LOCAL_RECOVERY.md) for the limits of the locator.

## Small batch output

* `review` with exit 0 includes `payload.attempts` and `conflicts`. The rows retain input order. Conflict positions start at 1 across the flattened batches. Keep the source-to-row map private. Local conflicts identify reused authorization or transfer references across purchases and changes of terms, authorizations or transfers within a purchase. They cannot establish misconduct or payment.
* `hold` with exit 2 gives one reason and no partial output. Stop on any other error or unexpected output. Do not split an oversized group blindly. A duplicate can cross the split.
* All proof and authority flags remain false. Nothing is sent. If independently allowed, only the **payload** object is shaped for `guild_x402_reconcile`. This is optional. The payload still discloses relationships between attempts, delivery and settlement states. Keep it offline if those are sensitive. Never upload the input or send synthetic outcomes as feedback.

[Machine-readable test](service.json) · [Source](align.py) · [Adapter tests](test_align.py) · [Offline tests](test_offline.py)
