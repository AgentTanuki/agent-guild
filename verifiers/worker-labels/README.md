# Combining receipts from different workers

Two workers can both use the number 1 for unrelated transfers. They can also use different numbers for the very same event. The number has meaning only in the batch that assigned it. Adding worker names to every number solves the first problem and leaves the second.

Use this adapter on the coordinator's machine when it has an independent, trusted way to match local labels to the underlying objects. It generates a fresh 1–32 numbering for each kind of reference. It flags cross-order reuse before any network request. Everything runs locally with the Python 3.10+ standard library.

## Reproduce the example

```sh
cd verifiers/worker-labels
python3 -IB test_align.py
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

## Input contract

The CLI reads one UTF-8 JSON object with two arrays, `batches` and `trusted`. The [example](example.json) shows every required field. The Python entry point `align.review(raw_bytes)` applies the same validation. It accepts up to 192 KiB, rejects duplicate JSON keys and accepts integers only for numeric fields.

Each batch contains a unique `source` and 1–32 `attempts`. Use at most 32 attempts in total. Each attempt has `purchase`, `terms`, `authorization`, `settlement` and `delivered`. Include `transfer` exactly when settlement is `confirmed`. The references are local integers 1–32. The [recovery contract](../../docs/PURCHASE_RECOVERY.md) describes the optional response, job lookup, status fee and refund states. An omitted or unspecified status fee on an undelivered attempt becomes `unknown`.

Each trusted book has the corresponding `source` and four dictionaries keyed by the exact decimal strings of the labels used in that batch. Use an empty `transfer` dictionary if none were observed. Within one source, one object must have one label per kind. Across sources the coordinator must reuse the same handle for exactly the same object, including across restarts.

| Dictionary | Value kept locally by the coordinator |
| --- | --- |
| `purchase` | Handle for a stable logical order, unchanged across retries or changed terms |
| `terms` | Handle for the exact method, URL, body, payer, payee, asset, network and amount |
| `authorization` | Handle for one original authorization, independent of delivery |
| `transfer` | Full matched record from the [local locator](../../sdk/agentguild_recovery.py) |

Use opaque nonzero 32-character lowercase hexadecimal handles in the first three dictionaries. They are independent namespaces. Never use payment signatures, keys, raw order data or authentication material as handles.

The supported transfer source is the existing locator for a single direct, finalized Base USDC transfer. It returns `matched_finalized_transfer`. The adapter checks the reported network, token, transaction, block, adjacent authorization and transfer log indices and finalization height. An advancing observation horizon does not change the event. Conflicting coordinates, an unsupported chain, a cancellation or multiple direct pairs in one transaction cause a hold. No network lookup is performed. See [local receipt matching](../../docs/LOCAL_RECOVERY.md) for the limits of the locator.

## Output contract

* `review` with exit 0 includes `payload.attempts` and `conflicts`. The rows retain input order. Conflict positions start at 1 across the flattened batches. Keep the source-to-row map private. Local conflicts identify reused authorization or transfer references across purchases and changes of terms, authorizations or transfers within a purchase. They cannot establish misconduct or payment.
* `hold` with exit 2 gives one reason and no partial output. Stop on any other error or unexpected output. Do not split an oversized group blindly. A duplicate can cross the split.
* All proof and authority flags remain false. Nothing is sent. If independently allowed, only the **payload** object is shaped for `guild_x402_reconcile`. This is optional. The payload still discloses relationships between attempts, delivery and settlement states. Keep it offline if those are sensitive. Never upload the input or send synthetic outcomes as feedback.

[Machine-readable test](service.json) · [Source](align.py) · [Tests](test_align.py)
