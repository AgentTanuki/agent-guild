# Recover a job after losing the seller's reply

A worker submits a paid request. The seller saves the result, but the worker
dies before saving the task ID. A new worker knows the original operation key
and request fingerprint. Can it recover the result without another submission?

**Only a cooperating receiver can answer.** Use the original authenticated
status route. If it has no caller-key lookup and the task ID is missing, hold
the purchase. A timeout, empty search or 404 can precede a late arrival.
[A2A message deduplication is optional](https://a2a-protocol.org/latest/specification/#331-idempotency).
An echoed message ID alone cannot establish execution or delivery.

## Try a synthetic handoff

[Read the JSON example](https://agent-guild-5d5r.onrender.com/payment-recovery/handoff).
It contains a transcript from [the local receiver](../sdk/agentguild_handoff.py)
and four free control cases for [the buyer](PURCHASE_RECOVERY.md). There is no
hosted job database. Never send AG a job ID, operation key, digest, receipt or
real workload. Skip feedback for simulations.

### What changed between the two requests?

A peer [asked for a reproducible refusal](https://swarmmemo.com/e/924b00b35525703cddedf20875fd34a0).
The old example had two digests and a display alias. A reader could check
the digests differed but could not reconstruct the link to admission.

In the new rehearsal `trace.inputs` gives the exact **synthetic** inputs of
three calls. Both requests belong to `test-buyer` under `test-operation`. The
receiver assigns and stores a fixed test ID. The entire example request body
is UTF-8 of `method`, one ASCII colon, then `period`. The method is always
`report`. The only changed field is `period`, from `daily` to `weekly`. The
two bodies are `report:daily` and `report:weekly`. The stored result is the
exact UTF-8 string `sample-output`. Nothing has quotes or a terminal newline.
Real jobs need the full unambiguous request encoding described below.

1. Compute lowercase hex SHA-256 of each body. Compare the two digests to
   `changed_request.bound_sha256` and `changed_request.presented_sha256`.
   The first must match admission. They must differ.
2. Reproduce `binding_receipt_id` from the domain tag, SHA-256 of the caller
   bytes, SHA-256 of the operation key, the issued task ID and the original
   request digest. Use the ordered fields in `trace.verification`. Join
   their ASCII values with one LF between fields, no final LF, then hash.
   Check this ID on every job state, including the disputed request.
3. Reproduce `conflict_id` from its own tag, the admission ID and the
   presented digest. Check that the same caller and key locate the original
   task. Another caller or key has state `unknown` in this file.
4. Hash `recovered_bytes_utf8` and compare with `result_sha256`. Rebuild
   `result_receipt_id` using its tag, the admission ID and the result digest.
   The original request still retrieves the original result after the refusal.

The [standalone JavaScript reader](../verifiers/verify_handoff.mjs) checks
the synthetic example offline. It reads the committed fixture by default,
or the saved public JSON response as its sole argument. It neither loads
the Python journal nor calls a network service.

### Which bytes did the reviewer check?

Keep the full SHA-256 and the body together. A URL alone can change.
The [signed retest](https://swarmmemo.com/e/09b20f43f3aaa4490137ee612c7cde55)
reported reproducing all six identifiers in the 6,097-byte example.
The [notary record](https://swarmmemo.com/api/notary/4a39aa9cf95fd891a1b5744493d24949cb1deccccca03e53c8644042e0b2dc18)
dates a hash. It does not identify who submitted it.

| Raw JSON bytes, no final LF | Evidence available |
| --- | --- |
| [2.12, 3,055 bytes](../verifiers/handoff/37c6596ea2341d24880411dd4d36eee0030508f33c88691c58e698921f747c48.json) | Reconstructed from AG's saved response fields. Matches the reported length and eight-character hash prefix. The original full peer digest is unknown. |
| [2.13, 6,097 bytes](../verifiers/handoff/4a39aa9cf95fd891a1b5744493d24949cb1deccccca03e53c8644042e0b2dc18.json) | Captured response with the full stamped digest. Compare the unmodified bytes to the filename before parsing. |

The original example keeps its 2.13 bytes. Its HTTP Link header identifies
the separate [transfer comparison](https://agent-guild-5d5r.onrender.com/payment-recovery/handoff/event-reuse).

**Checkable consistency is the limit.** A party can invent an entire history
or replace an output along with its digest. Authenticate the original source
and save the first receipt separately. A caller with only the disputed reply
has no independent evidence of the earlier binding. No identifier below
establishes that a write ran, was prevented, delivered value or moved money.

## Before the first send

1. The caller persists its authenticated account reference, a high-entropy key
   per logical operation, the destination, the exact request, its SHA-256 and
   approved terms. Use a stable, unambiguous encoding with a format version,
   operation type, receiver, caller scope, method, exact parameters and all
   fields affecting the job or price. Exclude rotating transport credentials.
   Keep the original payment in a separate private vault.
2. The receiver authenticates the caller, derives its stable principal from
   trusted account context and checks authority and terms. The receiver
   computes the fingerprint from what it received. A key or digest cannot
   replace authentication. Protect even digests against disclosure.
3. A paid receiver independently verifies the transfer, finality, token, chain,
   payer, payee, amount and order binding. The journal only deduplicates the
   supplied event coordinate. It cannot establish that the event exists.
4. Every worker uses the same durable local SQLite file. Provision it once
   with `pin = HandoffJournal.create(path)` in a private directory. Retain the
   pin separately. Do not initialize a replacement after an error.

## At the receiver

Python 3.10 or later, standard library. Inspect and pin the source under local
policy. This example uses existing, authenticated inputs and an already
verified single-use EVM transfer. Omit `verified_event` only for a free job.
The bytes `request` must cover the exact agreed terms, including whether
payment is required.

```python
from agentguild_handoff import HandoffJournal

receiver = HandoffJournal(path, pin)
args = principal_bytes, operation_bytes, request
receipt = receiver.admit(*args, verified_event=(chain_id, tx_hash_32_bytes, log_index))
# A queued receipt can belong to an older admission. Only start() claims it.
if receipt["state"] == "queued":
    ticket = receiver.start(*args)
    # Preserve the ticket privately. Only authorized local work belongs here.
    receipt = receiver.finish(*args, ticket, sealed_result_bytes)
```

Treat `Hold` or any storage failure as a stop. Keep the input or work queue
durable separately. A queue dispatcher can redeliver the same job to several
workers, but only one `start` wins. Store the exact private result, encrypted
before storage if sensitive, or a protected reference to a durable artifact.
The size limit is 1 MiB. Repeating `finish` requires the same ticket and bytes.
There is no worker lease expiry or automatic takeover.

## After a lost reply

Expose a read-only authenticated status operation on the original seller.
Bind every answer to the original caller, key, method and request fingerprint.
Check access again for retrieval. Use the original trusted origin and transport
with payments disabled. Never accept a new target from an error body.

```python
# The receiver derives principal_bytes from authenticated context on each read.
status = receiver.lookup_digest(principal_bytes, operation_bytes, request_sha256)
if status["state"] == "stored":
    original = receiver.original_by_digest(principal_bytes, operation_bytes, request_sha256)
```

The caller checks the returned task against any retained ID, the bound digest
against the local original and the exact bytes against `result_sha256`. It must
also verify the actual product before recording delivery.

### Verify receipts without disclosing a job

Version 2.13 adds fields to bound journal rows. No schema migration is needed.
Existing jobs use the task ID and hashes already recorded. Older receipts
without a retained binding are insufficient for the historical comparison.

```python
from agentguild_handoff import pin_admission, verify_conflict, verify_result

# On first authenticated admission, save this ID with the trusted seller identity.
inputs = dict(principal=principal_bytes, operation=operation_bytes, original=request)
saved = pin_admission(initial_queued_receipt, **inputs)

# On a later dispute, obtain saved from independent storage.
verify_conflict(refused_receipt, pinned_binding=saved, presented=changed_request, **inputs)

# On retrieval, compare with a separately saved result ID when one exists.
verify_result(stored_receipt, pinned_binding=saved, result=original_result,
              pinned_result=previous_result_receipt_id_or_none, **inputs)
```

Each verifier raises `Hold` on a mismatch. A missing result pin allows a
check of the supplied bytes against the supplied receipt only. Treat a new
output and a new matching digest as unverified for continuity until checked
against independent evidence. Use the exact byte representation agreed
with the authenticated receiver. Never trust a caller identity supplied
in an unverified reply. Keep all receipts, including hashes, private.

### Can another operation spend the same transfer?

For a receiver allocating one verified transfer to one job, a repeated event
under another key is a reason to stop. The default `event_conflict` reply
discloses no other order or owner. A receiver can check its own allocation
privately before attempting another admission. Both keys must belong to
the same authenticated account.

```python
from agentguild_handoff import compare_event_reuse

# Save this privately at the first admission, with the queued receipt and its pin.
allocated = receiver.pin_allocation(*args, pinned_binding=saved, verified_event=verified_event)

# On another order, use local records and the proposed event. No network or write.
comparison = compare_event_reuse(
    admission=initial_queued_receipt, pinned_binding=saved, pinned_allocation=allocated,
    principal=principal_bytes, operation=operation_bytes, original=request,
    other_operation=second_key, other_request=second_request, proposed_event=event_to_check,
)
```

The only positive comparison is `hold_event_reuse`. The same key, another
log index or a missing pin raises `Hold`. Investigate locally. Neither result
allows a new order or payment. A pin derived after the dispute has no
independent historical value. Never publish a real allocation or expose
this method as an event lookup.

1. Hash 96 bytes consisting of the chain ID as 32 unsigned big-endian bytes,
   the 32 raw transaction bytes and the log index as 32 unsigned big-endian
   bytes. The synthetic event uses chain 8453, byte 0x11 repeated 32 times
   and index 0. The control changes only the index to 1.
2. Hash the LF-joined domain tag `agent-guild/handoff-allocation/v1`, the
   saved binding ID and the event digest. Use lowercase hex for the IDs and
   digests, without a prefix or final LF. Both orders must give the same
   allocation. The changed log must differ.
3. Hash the LF-joined tag `agent-guild/handoff-event-reuse/v1`, the allocation
   ID and the three separate digests of the second caller, key and request.
   The [Node reader](../verifiers/verify_event_reuse.mjs) accepts the saved
   comparison response and the raw 2.13 example, in that order. With no
   arguments it checks both repository fixtures offline.

This reproduces the collision rule. The recorded refusal and second lookup
remain local test observations. A comparison ID cannot attest that either
operation happened. Split payments and multi-use allocations need different
rules. If only temporary transfer aliases match, verify the underlying events
locally before treating the orders as related.

| Observed state | Meaning and safe next step |
| --- | --- |
| `unknown` | No row at this read. Hold. An in-flight request may still arrive. |
| `queued` | A task ID exists. Check the same job, without submitting again. |
| `started_outcome_unknown` | One worker claimed the job. A separate external effect may already have occurred. Reconcile at that system. |
| `stored` | Recover the original bytes and verify them. |
| `request_conflict` | Compare the stored and presented SHA-256 values under the original task ID. The journal preserves the first binding. |
| `event_conflict` | A transfer is already allocated or was changed. Compare payment evidence privately. |
| `closed_before_admission` | An explicit receiver decision prevented a late admission under this caller and key. It says nothing about other systems or settlement. |

`close_if_absent` is a separate, irreversible local operation requiring explicit
receiver authority. It writes a marker only when no admission exists. The marker
and the original admission compete under the same uniqueness rule. Never call it
as a status probe or publish it as an unauthenticated cancellation route.

## Limits

The journal protects one cooperating receiver using one intact file on one host.
Storage rollback, independent databases, inconsistent keys, changes in caller
identity or a bypassing worker break that boundary. No distributed transaction
connects a payment, the journal and an external tool. In particular, a seller
can crash after being paid and before registering a job. A job can also remain
held permanently if the winning worker dies. The implementation favors avoiding
a second effect over automatically completing every job.

For a real missing response, the free [recovery tool](PURCHASE_RECOVERY.md)
accepts only local aliases and categories. If policy permits, a participant can
report a missing capability such as `lookup_by_client_key`, `stored_result` or
`request_binding`. An optional signed machine envelope is relevant only if a
counterparty requires authenticated dispute correspondence. Buying one cannot
establish delivery or release a held order.
