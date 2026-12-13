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

To check the transcript without trusting the receiver, hash the exact UTF-8
string values of `trace.original`, `trace.changed` and `trace.recovered_bytes_utf8`
with SHA-256. Compare the first two digests to `changed_request.bound_sha256`
and `changed_request.presented_sha256`. They must differ. The original digest
and task alias must match the admitted job. The third digest must match
`after_lost_reply.result_sha256`. This checks internal consistency. It cannot
prove execution, signer identity, quality or a real payment.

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
