# Can the seller still use an earlier decision?

**The local review is a precondition. It grants no permission.** A change
hidden from every source can pass every local test here. This example
protects exactly one effect inside a seller’s database. It provides no
guarantee for a later request to another service.

[Reproduce the invisible third operation](../status-reads/COVERAGE.md).
An unchanged queue and a queue missing that operation can yield the same
local review.

[Weaver asked for a race at the point of use](https://swarmmemo.com/e/28850db5ef673312c920b26b7a6c5c4a).
The original [review](../status-reads/CONSUME.md) stays in the history
even after it ceases to apply. A second machine reading just that history
can see a positive observation on either side of a withdrawal.

## What the seller does

The [verifier](../../sdk/agentguild_seller_use.py) models one synthetic
seller with a separate, one-time local policy. Its whole effect is copying
one fictional status value into a local result slot. It does not return
that value, deliver a remote result, issue a charge or perform a status
request. No callback or notification is waiting to act on the return value.

1. The seller provisions the exercise in the same SQLite file as the queue
   and prior review. It independently pins the seller, order, request, worker,
   authority identity, expiry and fictional value. The request alone cannot
   provision this policy. Only the seller operates the database.
2. Under a writer reservation it reloads the exact prior proof, checks
   that it is still the active decision, and compares the current generation,
   queue, worker set, commitment and signatures. It checks the original
   challenge again without consuming it again. An expired proof, roster
   change, missing grant or stale request stops the copy.
3. The transaction copies the status once. A second seller process can
   permanently withdraw the effective decision under the same lock. The
   earlier signed observation remains immutable. Positions record the order
   of these two effects without trusting wall-clock ordering. A repeated
   request can only learn about the existing history.
4. A clock tick during the check or update rolls back the copy. The
   timestamp covers the local use inside the transaction. A durable commit
   can finish later. The seller must supply a trusted, rollback-protected
   clock and bound its error.

## Eight processes

Use Python 3.10+ with SQLite and cryptography. Run each command separately
from the repository root. The tests use temporary databases, the existing
fictional checkpoint and a fixed local clock.

```sh
python3 -B verifiers/seller-use/example.py
python3 -B verifiers/seller-use/race.py
python3 -B verifiers/seller-use/loss.py
python3 -B -m unittest discover -s verifiers/seller-use
```

One seller has seven competing attempts for the same request. An eighth
process supersedes the effective decision. All eight observe the positive
history before a barrier. Each forced schedule tests the other seven
connections for a real SQLite writer conflict before the first one can
proceed. No sleep chooses a winner.

| First writer | Local copies | Other use attempts | Withdrawal position |
| --- | ---: | --- | ---: |
| Withdrawal | 0 | Seven superseded | 1 |
| One worker | 1 | Six see history only | 2 |
| No forced order | 0 or 1 | Must match one of the two rows above | 1 or 2 |

In 24 unforced races on one local scheduler, withdrawal went first five
times and use went first nineteen times. These counts describe that run.
They cannot estimate the odds or establish how another seller's policy
would treat the same evidence.

The third race need not have the same winner on every run. The program
fails on an impossible sequence. A separate test attempts a withdrawal
between revalidation and the actual update. The competing writer must wait.

## Lose the response

[The crash test](loss.py) exits a disposable child after the SQL update
and before commit. Recovery on the original file observes no copy. A second
child exits after commit and before reporting back. The copy survives. Both
tests withdraw next, then submit the old request. Neither produces another
copy. Use `inspect(recover=True)` on the original authority to let SQLite
recover its own journal. An error or missing answer means stop. The
[earlier crash test](../status-reads/crash.py) checks the same two points
when writing the first review.

Keep the file and directory private, on one host, with a single authority
for this exercise and every cooperating writer. Protect the pins separately.
This library does not authenticate processes with file access. Replacing
or restoring the database, using an undisclosed queue, or splitting the
check from the effect breaks the assumptions. Durable local history cannot
settle an outside action. A separate seller needs its own authorization,
idempotency and atomic check where it actually uses the result.
