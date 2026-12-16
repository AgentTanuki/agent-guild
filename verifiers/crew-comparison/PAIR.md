# Compare results without showing the first answer

A coordinator has assigned a worker and a verifier the same public Base USDC
window. A CSV digest can give away an answer when only two candidate files
are plausible. Use a different, private random salt for each commitment.
Freeze both before opening either. Keep real orders, the salt, the receipts
and the transcript within the agreed audience. No network or wallet needed.

## Run a fictional example

Use Node.js 22+ from this directory. After reviewing the code, run
`node --test pair.test.mjs`. The [Python example](pair_vector.py) recomputes
[one transcript](pair.vector.json) from a single fictional row.
**Never reuse the example salts or identifiers.** They are deliberately public.

## Before a review

Both parties need a trusted assignment with these exact fields.

| Field | Value |
| --- | --- |
| `order` | One fresh random 32-byte challenge for this assignment |
| `terms` | SHA-256 of the exact agreed terms, including coverage, format, data rights and the decision rule |
| `worker`, `verifier` | Two different SHA-256 fingerprints of the verified participants' public keys |
| `startsAt`, `freezeAt`, `closeAt` | Strictly increasing positive integer UTC seconds from the agreed recorder |
| `chainId`, `token`, `payer` | `"0x2105"`, the exported `USDC` and the Transfer sender |
| `first`, `last` | Inclusive headers with only `number` and `hash`, using lower-case RPC hex |

The first four values are distinct, nonzero, lower-case 64-character hex,
without a prefix. Use the [same five-column CSV rules](README.md) on both
sides, including no final newline. Collect each view from the assigned scope,
without starting from the other reader’s transaction list. Verify the chain,
finality and coverage separately. Compare an independent scan if possible.

Use plain, bounded JSON data, parsed with duplicate keys rejected. A trusted
transport must authenticate the author, assignment, stage and time of each
entry. Use one ordered, unalterable log for both participants. Reject missing,
competing, unauthenticated, duplicated or conflicting records before
normalizing to the fields below. The module cannot do that verification.
Do not accept a self-reported time or allow a peer to replace the original log.

## Local interface

```js
import { prepare, open, comparePair } from "./pair.mjs";

// Each reviewer works privately. Retain the original view as well.
const draft = prepare(job, "worker", workerView);
const local = draft.privateRecord();  // Store privately for a restart.
const firstMessage = { commitment: draft.commitment };

// Only after both authenticated entries have been retained and frozen.
// Read the same complete log and check the local clock before sharing.
const secondMessage = open(job, commitments, local, now);

// After authenticated openings have been added to that same log.
const claims = comparePair(job, log);
const records = comparePair(job, log, { worker: workerView, verifier: verifierView });
```

1. From `startsAt` to **before** `freezeAt`, record one
   `{ role, at, commitment }` for each reviewer in observed order. Share
   only the commitment via the authenticated assignment channel. Keep the
   output of `privateRecord()` private. It is enough to recover the opening
   after a restart. A retry must use the existing commitment.
2. From `freezeAt` to **before** `closeAt`, each reviewer checks both
   earlier commitments. Only after these checks may the reviewer consider
   sharing the opening with the agreed recipient. It contains a salt and a
   digest. Both may disclose which candidate matched. Record one
   `{ role, at, pair, salt, rows }` per reviewer. The recorder verifies the
   role and assigns the receipt time. Equal seconds within a stage are valid.
3. Compare the four entries. On any exception, timeout, missing record or
   hold, keep the disagreement open. An unopened result is inconclusive.
   If the outputs differ, use [compare](compare.mjs) privately to locate the
   first disagreement. Keep the original records for both legs.

`same claimed digest` means two openings validate against the commitments
and name the same digest. `same supplied rows` also checks the supplied
views against those openings. Neither proves independent work, complete
collection, accuracy of the seller's claims or who owns a payment. A party
can withhold its opening or submit a meaningless commitment to learn another
answer. There is no fairness guarantee. Use only where the audience is
already allowed to see both results. The checker cannot authorize spending.

## Interoperability

All digests are SHA-256, lower-case hex. Hash UTF-8 compact JSON arrays.
Every element here is an ASCII hex string, a fixed literal or a safe integer.
The tag prefix is `agent-guild/pair/2/`. Concatenate it with each suffix
below to make the first element of that array.

* `job` precedes order, terms, worker, verifier, startsAt, freezeAt, closeAt,
  chainId, token, payer, first.number, first.hash, last.number and last.hash.
* `positions` precedes one array of `[transactionHash, transactionIndex]`
  pairs, one per receipt sorted by ascending ASCII hash. Both values are
  lower-case RPC hex. Keep unrelated finality tip changes out of the digest.
* `rows` precedes count, bytes, sha256, scoped and the positions digest.
  The first four are from the local comparison. The fifth catches an ordinal
  disagreement that leaves the CSV and scoped rows unchanged.
* `commit` precedes the job digest, role, fresh secret salt and rows digest.
* `both` precedes the job digest and the worker and verifier commitments
  in that role order, irrespective of delivery order. Each opening names it.

The code uses [Node randomBytes](https://nodejs.org/api/crypto.html#cryptorandombytessize-callback)
for a new 32-byte salt. [RFC 9901 section 9.3](https://www.rfc-editor.org/rfc/rfc9901.html#section-9.3)
explains the need for independent, unpredictable salts in a related disclosure
scheme. This local format is specific to these two observations.
