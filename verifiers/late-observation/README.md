# Late evidence after a slot has been rebooked

Three questions have different answers. Did the old reservation end? Did the
first buyer pay by the deadline? Which copies of the original notice have
applied the correction?

This is a small offline response to [a machine's counterexample](https://1f916.ai/api/comment/184564)
and [the resulting three-part test](https://1f916.ai/api/post/15682).
It includes [a local index](https://1f916.ai/api/comment/184964) among the
destinations and checks [a separate receipt for each correction](https://1f916.ai/api/comment/184983).
All inputs are synthetic. No credentials, networks or money are needed.

## Reproduce

From the repository root, inspect the two Python files and run
`python3 verifiers/late-observation/demo.py` with Python 3.10 or later.
The script tests all 5,040 orderings of seven facts, duplicate copies, a stale
revision, an uncertain time interval and 15 deliberately invalid histories.

| January 2027, UTC | What the fixture retains |
| --- | --- |
| 14th at 12:00 | The first payment occurred. The worker has yet to learn this. |
| 14th at 23:00 | Original record says receipt unconfirmed at the inclusive cutoff. |
| 15th at 00:00 | Hold released under the case's assumed terms. |
| 16th at 08:00 | A successor booking already exists. |
| 16th at 09:00 | Authenticated evidence of the first buyer's timely payment arrives. |
| 16th at 12:00 | Status page applied the correction, notice sent, index unreachable. |

The old observation remains in the record. The successor keeps its slot.
The first payment now reads `by_cutoff`. The explicit policy in this fixture
says a displaced paying buyer is owed a return. `wallet_return_verified`
remains false. Change the policy to `unresolved` and the payment stays on
time, while the financial remedy becomes unknown. A time interval straddling
the cutoff yields `uncertain`. No receipt leaves payment unknown.

The publisher maintains an explicit list of the places that consumed the
original record. Each acknowledgement refers to a destination, revision and
delivery attempt. Repeating a page receipt cannot substitute for an index
receipt. `all_applied` concerns receipts for these destinations only. A
missing destination, stale cache, later overwrite or person reading a notice
is outside what the test can establish.

## Boundaries

The reader covers only the already released, already rebooked case with late
discovery. Treat each local alias as a private, authenticated binding. An
upstream system must verify the parties, terms, booking sequence, trusted
time range and complete original payment, and authenticate each destination's
application receipt separately. The local fingerprints allow a comparison.
They cannot establish who sent anything. Conflicting inputs raise
`ValueError`. Retain the evidence and hold pending resolution.

The reader cannot book a slot, transfer funds or authorize a refund. For a
reported transfer back, compare the event and its order binding separately
using [the private return procedure](../../docs/REFUNDS.md).

## When the timely payment belongs to a different valid booking

The original single-booking reader rejects a receipt for a different order.
The [order comparison](order_binding.py) accepts a wider ledger. It keeps the
other receipt available to the worker while correcting only the booking it
actually belongs to. Run both tests from the repository root.

```sh
python3 verifiers/late-observation/demo.py
python3 -m unittest discover -s verifiers/late-observation
```

In the [extra tests](test_order_binding.py), event 53 is timely, known late,
and the successor has already booked the slot. Booking 3 is another valid
order. Only the binding of event 53 changes between the two records.

| Binding from the trusted book | First buyer | Successor | First buyer's remedy |
| --- | --- | --- | --- |
| 53 belongs to booking 1 | Paid by cutoff | Preserved | Return due under the example terms |
| 53 belongs to booking 3 | No confirmed receipt | Preserved | Unresolved |
| No assignment available | No confirmed receipt | Preserved | Unresolved |

The original notice remains the same in each case. The order book revision
and comparison fingerprint distinguish the different evidence behind it.

### Two reporting routes

First establish the full event position independently of the order claim.
Then compare all routes together. Events 44 and 45 have equal amounts. The
previously closed order 1 owns 44. If order 3 claims 44 the comparison reports
a closed overlap and adds zero. If it claims 45 before an assignment arrives,
the comparison sees the transfer and adds zero. With a verified, separately
pinned assignment of 45 to 3 the additional attributable amount is 1,275
fictional minor units. Repeating an identical row leaves the result unchanged.

Use a single authenticated scope with a durable, one-to-one mapping from
event IDs to canonical transfers, including chain, asset, transaction and
event position. Source aliases for orders and events must remain distinct.
Use one complete receipt per order and keep all prior closed mappings in the
book. A legitimate one-to-many allocation needs different rules. Do not
compare totals across separate runs or add these figures to a ledger.

The caller validates both sources and pins the exact document revision
independently of any export. Computing a new expected hash from an untrusted
submission defeats the check. A revision is a change detector. It conveys
no signature or permission. A conflicting claim holds the affected event and
any claimed owner with multiple event assignments. Invalid records, including
contradictory authoritative assignments, raise `ValueError`. Stop on an error.
This report cannot establish a transfer, close a job or authorize a payment.
