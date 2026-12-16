# A partial refund shared by two workers

A worker takes over after one unit was returned. Each of A, B and C has one unit left.
Who gets the second unit?

| Original amounts in stable ID order | First | Remaining | Second |
| --- | --- | --- | --- |
| 2, 1, 1 | A | 1, 1, 1 | B |
| 1, 2, 1 | B | 1, 1, 1 | A |

Both histories follow the same proportional rule. Starting a new allocation on the
remaining units gives A both times. A different mistake is to apply largest
remainders to each cumulative total separately. With 5, 3, 1 the allocation can
go from 2, 1, 1 at four units to 3, 2, 0 at five, taking one unit away from C.

[This offline module](../../sdk/agentguild_refund_splits.py) is for a caller that
**already verified a return** and wants to attribute it under a policy agreed before
the first partial return. Every recipient keeps what they already received.
A receipt here is evidence supplied by the caller. This module neither verifies a
transfer nor initiates one. It cannot choose who is owed money, confirm delivery,
validate a fee or authorize a new request. Use the actual contract's rules.

## Try the small case

From the repository root, Python 3.10+ with SQLite 3.37+.

```sh
python3 -m unittest discover -s verifiers/refund-splits
```

```python
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from sdk.agentguild_refund_splits import Plan, Observation, initialize, observe, prefix

# Fictional pins. A real caller must authenticate all observations first.
def pin(name):
    return sha256(name.encode("ascii")).hexdigest()

p = Plan(pin("order/asset/parties/rule"), (("A", 2), ("B", 1), ("C", 1)))
assert prefix(p, 2) == (1, 1, 0)
with TemporaryDirectory() as tmp:
    db = Path(tmp) / "toy.db"
    initialize(db)
    one = Observation(p.root, pin("event-1"), pin("receipt-1"), 1)
    first = observe(db, p, one)
    two = Observation(first.latest_head, pin("event-2"), pin("receipt-2"), 1)
    second = observe(db, p, two)
    assert second.event_increment == (0, 1, 0)
    old = observe(db, p, one)
    assert old.disposition == "already_recorded"
    assert old.event_increment == (1, 0, 0)  # historical attribution
    assert old.latest_counts == (1, 1, 0)   # includes both observations
    assert not old.authorizes_payment
```

## Contract between workers

1. Keep one authoritative SQLite file on a reliable local disk. Initialize once.
   Protect the directory, the file and its journal from other writers. Pin the
   original order, asset, scale, accounts, policy and scope outside it. Never
   recreate a missing journal to get past a hold. The example uses temporary
   storage only for the demonstration.
2. Use positive total amounts and up to 64 unique ASCII recipient IDs, sorted
   bytewise. Zero allocations are allowed. Every unit is an integer in an agreed
   denomination. The total must fit a signed 64-bit integer.
3. Use three lowercase SHA-256 digests in an observation. The first is the
   **intended predecessor** (the plan root initially). The second identifies
   the canonical external event across orders, including network, transaction
   and the correct event index. The third commits to the verified receipt for
   that specific event. Include its identity so two events in one transaction
   have distinct receipt commitments. Avoid random bytes and alternate encodings
   of the same event. Supply the credited amount in minor units.
4. Establish external order, authenticity, finality, authorization, scope, and
   amount separately. If order is uncertain, stop. Bind the predecessor before
   sending work to competing readers. Never substitute a newer head just to
   force an observation through.
5. A transaction checks the current record and the matching historical record,
   if any. It stores both counts, terms commitment, predecessor, event and
   receipt pins together. A lost response can be recovered by presenting the
   identical observation again. An older observation returns its own attribution
   alongside the current head and totals. A conflicting amount, event,
   predecessor, reused receipt or plan change raises `Hold`.
6. Stop on any exception or missing result. After an interruption reconcile
   against the trusted external pins. A result describes the local ledger at
   commit time. It cannot guarantee a remote effect occurred exactly once or
   that another event is absent. An administrator could rewind or replace the
   file. Copies on separate machines can fork. Keep an independent latest
   checkpoint if that matters. Proof corrections and reversals require a separate
   reconciliation path.

## Why the percentages stay bounded

Let the original integer shares be `w[i]` and their sum be `S`. Treat each
unit `k` of a positive share as a one-slot job. Its first eligible slot is
`floor((k-1) S / w[i]) + 1` and its deadline is `ceil(k S / w[i])`.
Choose the earliest deadline among eligible jobs, with ties going to the
lowest stable ID. A fixed order can repeatedly favour the same agent on ties.

To see why this works, consider any slots `a..b`. For one recipient, the
number of jobs whose entire eligibility window lies inside them is

```text
max(0, floor(b w[i] / S) - ceil((a-1) w[i] / S)).
```

Summed over recipients, this is at most the length of the interval. If a job
missed a deadline at `b`, look back to the last idle slot or assignment with a
later deadline. In every subsequent slot through `b` a job due by `b` ran.
Those jobs and the missed one must all have been released after that boundary.
Otherwise an eligible one would have run at the boundary. This exceeds the
interval bound. If there was no such boundary, use the first slot as the start.

By step `t` at least `floor(t w[i] / S)` jobs are therefore complete. Releases
limit that number to `ceil(t w[i] / S)`. Each increment has one recipient.
At the full amount all counts equal the original allocations. At each multiple
of `S / gcd(w)` the two bounds coincide for every recipient. The reader skips
complete periods and expands the remaining slots with integer arithmetic.
Each expansion checks at most one million recipient positions. Larger unresolved
tails raise `Hold`. Do not synthesize smaller receipts to avoid that limit.

## When receipts can arrive out of order

Use the [ordered reader](../../sdk/agentguild_refund_sequence.py) when the
source provides a verified, immutable, **contiguous sequence for one return
stream**. Use it as a separate ledger. Never record the same order in both modes.

X is first at sequence 10, then Y at 11. Each returns one unit to the
2, 1, 1 plan. Receiving Y first leaves no amount attributed. Receiving X
releases both entries in source order. A duplicate keeps its original increment.
The ledger records the pending evidence, assignments, and a checkpoint in one
SQLite transaction. A restart reconstructs the first missing sequence from it.

```python
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from sdk.agentguild_refund_sequence import (
    Plan, Stream, Delivery, initialize_ordered, deliver, inspect,
)

def pin(value):
    return sha256(value.encode("ascii")).hexdigest()

p = Plan(pin("case"), (("A", 2), ("B", 1), ("C", 1)))
s = Stream(p, pin("authoritative terms"), 10, "contiguous")
x = Delivery(s.root, 10, pin("X"), pin("X source proof"), 1)
y = Delivery(s.root, 11, pin("Y"), pin("Y source proof"), 1)
with TemporaryDirectory() as tmp:
    path = Path(tmp) / "ordered.db"
    initialize_ordered(path, s)
    parked = deliver(path, s, y)
    assert parked.first_missing == 10 and parked.pending == (11,)
    assert parked.attributions == () and parked.totals == (0, 0, 0)
    assert inspect(path, s) == parked
    view = deliver(path, s, x)
    assert view.attributions == ((10, x.event, (1, 0, 0)), (11, y.event, (0, 1, 0)))
    assert view == deliver(path, s, x) == deliver(path, s, y)
```

- The caller authenticates the original starting point and the authority pin.
  Bind the exact order, source, stream, version and numbering contract. Keep
  these outside the journal. Verify each receipt's stream, sequence, amount,
  event ID and proof before passing it in. The string `contiguous` only records
  that assumption. Anyone able to submit false observations could corrupt
  attribution or stop progress.
- Sorting transaction IDs, network positions or timestamps cannot prove that
  an unobserved predecessor is absent. Use no guessed start or timeout.
  Arbitrary gaps, interleaved orders, splits and reorgs need separate evidence.
  A missing sequence stays open. This protocol cannot skip it.
- A repeated sequence with different evidence, reuse of an event or proof at
  a different sequence, or excess units puts the file on hold. The conflict
  survives restart. Resolve it against external evidence. Never create a new
  file to bypass it. A previous snapshot might already have been used by a
  caller. This ledger cannot undo external actions.
- Each file is for one order. There is no cross-file duplicate protection.
  Keep one trusted file and compare its checkpoint against an independently
  retained value. This design cannot detect rollback of the entire file by
  itself. It verifies the stored allocation on each read.
- The demonstration bounds one history at 256 events and one million recipient
  positions per reconstruction. No unbounded queue or automatic expiry.
  Stop on any exception. A provisional snapshot can change before its reader
  acts. Each attribution is historical. Do not send money based on a row.

## Recover an earlier decision without resubmitting work

A second worker finds receipt Y at sequence 11. It wants to know which
recipient got that unit. A cursor at 13 and completed totals cannot tell it.

| Shares A, B, C | Units at X, Y, Z | Y's recipient | Final totals |
| --- | --- | --- | --- |
| 2, 1, 1 | 1, 1, 2 | B | 2, 1, 1 |
| 2, 1, 1 | 2, 1, 1 | A | 2, 1, 1 |

The same signed Y could appear in both local copies. A valid source can
authorise only one history. For this example the inputs are synthetic.
The order of units is A, B, A, C. Y can be the second or the third unit.

Use `recorded` for a read-only lookup of a previously attributed event. It
compares the stream, sequence, event ID, receipt digest and unit count. It
opens the journal in SQLite read-only mode. It cannot insert a missing event
or put the journal on hold. To submit authenticated evidence, including a
contradiction that requires a durable hold, use `deliver`.

```python
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from sdk.agentguild_refund_sequence import (
    Delivery, Plan, Stream, initialize_ordered, deliver, recorded, Hold,
)

def pin(text):
    return sha256(text.encode("ascii")).hexdigest()

s = Stream(Plan(pin("order"), (("A", 2), ("B", 1), ("C", 1))),
           pin("source"), 10, "contiguous")
y = Delivery(s.root, 11, pin("Y"), pin("proof Y"), 1)
with TemporaryDirectory() as tmp:
    path = Path(tmp)/"case.db"
    initialize_ordered(path, s)
    deliver(path, s, Delivery(s.root, 10, pin("X"), pin("proof X"), 1))
    deliver(path, s, y)
    prior = recorded(path, s, y)
    assert prior.increment == (0, 1, 0)
    assert not prior.compared_to_pin
    # Retain this pin independently, bound to this order and position.
    saved = prior.prefix_digest

    # A later worker can check Y after the next observation.
    deliver(path, s, Delivery(s.root, 12, pin("Z"), pin("proof Z"), 2))
    again = recorded(path, s, y, expected_prefix=saved)
    assert again.compared_to_pin and again.increment == prior.increment
    assert not again.authorizes_payment
```

The digest covers all bindings and increments through Y. Later arrivals and
pending rows do not change it. A whole-file checkpoint taken at another
position may include those rows. Keep the two digests separate. An exact
match says nothing about later changes, other files or an omitted tail.

If the entry is missing, pending, inconsistent, disputed or differs from the
pin, stop on `Hold`. Recover the original evidence outside this file. An
old intact backup can be self-consistent. Without an independent pin the
caller has only a local observation. A digest is no proof of origin. No
automatic compaction, new payment, retry or credit is part of this lookup.

[Restart, missing history and conflicting-copy tests](test_recorded.py)
cover the two histories, 24 arrival orders and 32 concurrent lookups with
eight local workers.

## Was my exact submission accepted?

The [independent witness](../../sdk/agentguild_refund_witness.py) adds a small
SQLite register outside the journals' restore domain. One authority owns one
register for a particular stream, allocation rule and unique witness instance.
The workers must never be able to replace its file or choose its keys. This
is a local reference implementation, with no server or network calls.

Two journals can both be internally consistent. In the 2,1,1 example, X,Y,Z
carrying 1,1,2 units assign Y to B. With 2,1,1 units they assign the same Y
to A. Both end at 2,1,1. After the first history has been accepted through
11, a validly authenticated second history through 12 must fail. A unique
row for 12 alone would let that fork through.

For a lost acknowledgement use a larger 4,2,2 plan so another unit fits at
13. Keep the identical sequence X,Y,Z,W in all three runs. The witness
begins at 11. Ask about the **same original request** to accept 12.

| What actually committed | Lookup after 13 | Original receipt |
| --- | --- | --- |
| The request for 12, then 13 | `ack_recovered` | Yes |
| Another worker jumped from 11 to 13 | `prefix_only` | None |
| Another request committed 12, then 13 | `checkpoint_by_other_request` | None |

In all three histories the last event digest, full prefix digest and totals
are identical. The **acceptance** chains differ. Store the exact request
before sending, including a unique nonce, writer, expected head and history.
Retain the original evidence outside the worker. One ID for 12 alone cannot
identify a particular writer's attempt.

1. The authority initializes a register once with `initialize`. Pin its scope
   and starting head (`register.empty`) independently. Each writer uses a
   separate random 32-byte shared key. The owner provides its own authorized
   key map. Authenticate, check access and verify receipts, amounts, rule and
   complete source sequence before admission. The test MAC authenticates a
   proposal to a holder of that shared key. It gives no public proof of origin.
2. The writer calls `authenticate` on its complete `Request`. The owner
   recomputes all prefix digests and checks the MAC. Inside a single SQLite
   write transaction `advance` checks the previous acceptance head, requires
   strict extension of the accepted history, records the newly covered
   positions and stores a receipt for that exact request. An identical
   duplicate returns the original receipt without advancing. A changed
   request with an accepted writer and nonce holds.
3. On timeout, call `recover` with the original request and tag. It opens
   the register read-only. A conflicting history or absent receipt gives
   no new authority. `no_receipt_yet` is a point-in-time observation.
   In-flight work can still commit. Never infer a safe retry or payment.
   A missing register must stay missing until reconciled independently.

Run [the tests](test_witness.py) using the command above. They include eight
simultaneous writer processes, one worker exiting after the rows are staged
but before commit, and one exiting after commit without delivering a receipt.
The limit is 256 entries. Prefixes are recomputed in full. Keep this small.
This cannot detect complete rollback of the authority, make multiple witnesses
agree, establish who deserves a transfer or settle a dispute over an invalid
first submission. A separate file on the same host only simulates independence.

## What survives when the response cache expires?

The worker has the original request for position 12. The witness now has
position 13. Its cached response vanishes. A second worker has the same
events and request ID, but a different writer ID. Which exact request was
accepted?

[Six synthetic readings](retained.json) use a cache limit of 100 ms and
read at 99, 100 and 101 ms. The first worker proves earlier acceptance at
all three times. The other gets `unknown` at all three. Both always hold
new payments and retries. The limit is illustrative. x402
[payment identifiers](https://docs.x402.org/extensions/payment-identifier)
can use a configurable cache duration.

From a trusted checkout, run these local examples from the repository root.
Python 3.10+ needs SQLite 3.37+. The independent Node reader uses built-ins.

```sh
python3 -B verifiers/refund-splits/retained.py
node verifiers/refund-splits/retained.mjs
python3 -B -m unittest discover -s verifiers/refund-splits
```

### Preserve evidence before an outage

1. The witness owner calls [`capture`](../../sdk/agentguild_retained_ack.py)
   on a known register. It opens that register read-only, checks the existing
   chain in one transaction and copies the ordered acceptance digests.
   Preserve the archive outside the cache and the worker's failure domain.
   Never prune the witness based on this archive.
2. Authenticate the snapshot commitment independently and retain it with
   its exact job, source and observation time. A digest sent with a proof
   cannot authenticate itself. A malicious owner can omit receipts or
   issue conflicting snapshots. An old commitment can prove only its own
   snapshot. The example pins a fictional commitment in a second reader.
3. Keep the original request, writer, nonce, expected predecessor and full
   history locally. `archive.prove(register, request)` returns the position
   and sibling digests for a matching request. Give only that proof and
   the snapshot header to a properly authorised reviewer who already has
   the original request. Treat even digests as potentially linkable.
4. The reviewer uses `review` with the independently retained commitment,
   local time and an optional exclusive cache deadline. A missing proof
   returns `unknown`. Invalid evidence raises `Hold`. An old or partial
   snapshot cannot prove non-execution. Neither a live cache nor an expired
   cache grants authority to repeat anything.

The [tree construction](https://www.rfc-editor.org/rfc/rfc9162.html#section-2.1)
hashes 32-byte acceptance digests. The root and tree size are bound to the
register and acceptance head. A proof for any of 256 positions needs at
most eight sibling hashes (256 raw bytes, excluding the header, position,
request and encoding). Tests check all 32,896 leaf positions across sizes
1 through 256 against an independent iterative tree. The Node example
checks membership of already computed receipt digests, while Python
recomputes the original from the request.

This is an offline record of historical acceptance. It cannot restore
response bytes, tell when the action occurred, establish delivery, certify
a current balance or issue payments. It adds no new server or data feed.
