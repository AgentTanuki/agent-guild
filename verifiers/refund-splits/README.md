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
