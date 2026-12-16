# Can a second worker act on a stale queue?

**An operation hidden from every source is undetectable.** This experiment
only works when the coordinator owns the full local queue. Replaying a
private copy of another system's list cannot protect that system.

The named [unseen_queue_append control](COVERAGE.md) has exactly the same
local bytes as the unchanged queue. Its separately supplied inventory
reveals a third job. A missing inventory leaves coverage unknown.

The [original check](README.md#work-queued-after-signing) let two of 23
fictional inputs advance. Those were positive controls. Both contained
the same two deferred operations and workers, once in each order. The
signed work revision sorts the operation IDs and terms. It does not sort
a third operation out of existence. A fresh check still matters if the
live queue changes between comparison and use.

## Reproduce the race

Run from the repository root with Python 3.10+, SQLite and cryptography.
The examples use the public fictional checkpoint and temporary files. Each
trial has its own database, clock and simulated challenge. No network
requests, account credentials or payment instructions are involved.

```sh
python3 -B verifiers/status-reads/consume.py
python3 -B verifiers/status-reads/crash.py
python3 -B -m unittest discover -s verifiers/status-reads
```

Each of eight workers has the same earlier proof. Even when that proof
passes in isolation, only one worker can record a local review. Each of
the other seven receives `already_consumed`.

| Live queue before the race | Generation | Stored outcome |
| --- | ---: | --- |
| Original two operations | 7 | consistent_at_check |
| Third operation added | 8 | hold |
| Added and then removed | 9 | hold |
| New worker | 8 | hold |

The crash exercise stops one disposable child after the database update
but before commit. No partial verdict survives. A separate child exits
immediately after commit. Its review survives and another attempt fails.
An unfinished transaction says nothing about work outside the file.

## The only action here is saving the review

The [review store](../../sdk/agentguild_billing_review.py) takes the SQLite
writer reservation **before** reading the queue. It verifies the independent
checkpoint against the original provider signatures, the actual operation
set, the roster and the active challenge. It records the outcome and uses
up the challenge in one row update. A second writer cannot edit the queue
inside that comparison. A later edit remains possible. Inspect the reviewed
revision and current revision separately.

1. Use the exact [plan fields](consume.py) from a trusted local scheduler.
   Persist the original evidence, expected public keys, valid delegation,
   settlement bounds and the full state before issuing a challenge. Use
   fixed bytes for signed records. Never put credentials in the plan.
2. `BillingReview.create(path, config)` exclusively creates one private
   file with one initial queue, one identity and one random challenge.
   Preserve the identity separately. Register this file as the sole
   authority for the handoff. Keep one path per handoff and all cooperating
   writers on the same host. Never replace a lost file to obtain a new
   challenge. The deterministic nonce and time in the tests are for the
   fictional fixture only.
3. Obtain the exact signed checkpoint from the independently pinned
   coordinator. Every operation, contract or worker mutation goes through
   `replace` with the expected current revision. It advances the generation.
   A stale editor has to re-evaluate. New work needs a new agreement.
4. Use `consume(config=original, challenge=issued, checkpoint=raw)` on
   the original instance. The requester never supplies the live queue.
   A wrong request is refused. A matching challenge with an invalid proof
   records a hold. Missing evidence, a clock fault, a tick during verification
   or any exception means hold. Require a trusted, rollback-protected clock
   and a conservative error bound through the completion window.
5. Read a saved decision via `inspect()`. Use `inspect(recover=True)`
   after a crash so SQLite can recover its own journal in the private
   directory. Keep the order on hold if recovery fails or the review
   is outstanding. Never infer success or failure of a seller operation.

The timestamp refers to the local check. A durable commit can finish later.
The implementation cannot prevent storage rollback, detect dishonest
authorities, reserve a budget or make a network action atomic with SQLite.
Do not use the returned verdict as a permission token. A real action needs
its own authority, time checks and an atomic comparison at the point of
use. If that boundary cannot be enforced, hold.
