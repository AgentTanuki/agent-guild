# One worker checks the original job

If eight workers wake up after a lost reply, the status endpoint can receive
eight requests. Some status reads cost money. Use [the local journal](../sdk/agentguild_status.py)
to reserve one slot for an independently verified **free** status read.
This is an offline Python 3.10+ library. It never fetches a URL or sees a
payment payload. For the first payment, use the separate [purchase journal](PURCHASE_RECOVERY.md).

## Try a pending result locally

Save the reviewed source with the name `agentguild_status.py`. This example
uses fabricated labels and a throwaway database. No seller is contacted.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from agentguild_status import StatusJournal, Hold

with TemporaryDirectory() as private:
    path = Path(private) / "polls.db"
    pin = StatusJournal.create(path)
    journal = StatusJournal(path, pin)
    order = b"synthetic-intent"
    lookup = b"synthetic-principal-seller-read-route-task"
    journal.watch(order, lookup, max_reads=3, min_interval=10,
                  deadline=int(time()) + 600)
    flags = dict(verified_free_read=True, payment_disabled=True,
                 redirects_disabled=True)
    ticket = journal.claim(order, lookup, **flags)
    try:
        StatusJournal(path, pin).claim(order, lookup, **flags)
    except Hold:
        pass
    else:
        raise AssertionError("second claim should have failed")
    journal.record(order, lookup, ticket, outcome="pending", retry_after_seconds=30)
    print(journal.inspect(order, lookup))
```

Expect `state=waiting`, one reserved read and a future `next_check_at`.
Payment and replay flags stay false. A snapshot can become stale before use.
Only `claim` reserves the slot.

## Stop waiting without spending another worker's allowance

One order includes one free status check. Worker A reserves it and disappears.
There are two possible histories. The request never reached the seller, or
the seller used the allowance before the reply was lost. Both leave one local
reservation. Worker B's personal count of zero cannot distinguish the two.

Worker B can call `wait_plan` once with an **absolute** cutoff saved before
the handoff. Use UTC seconds and carry the same cutoff through restarts.
For the example above, immediately after the first claim and before recording
a response, the following reads local state only.

```python
stop_at = int(time()) + 15  # establish once for this wait
other = StatusJournal(path, pin)
plan = other.wait_plan(order, lookup, stop_at=stop_at)
print(plan["decision"], plan["cutoff"], plan["reserved_reads"])
```

The cutoff is the earlier of the waiting caller's limit and the original plan
deadline. At the cutoff the wait ends. The reservation remains in place.

| Decision | Interpretation |
| --- | --- |
| `wait_for_local_record` | A slot is already held. A local notification can wake the worker sooner. Stop waiting at the cutoff even if no notification arrives. |
| `wait_to_review` | A delay applies. The earliest local review time is `review_at_ns`. No earlier retry is safe. |
| `review_free_terms` | The local delay has elapsed. Verify current authority, the exact binding and zero charge independently. Only a successful atomic claim reserves a slot. |
| `stop_unresolved` | Return the unresolved outcome. Preserve the order and original evidence. No takeover, payment, replay or automatic extension. |
| `result_seen` | The snapshot shows a verified-result marker before the cutoff. Check the stored result and original order binding. |
| `result_seen_after_cutoff` | Keep the evidence with its observation time. Do not infer when the seller finished or silently change the earlier outcome. |

`wait_plan` returns immediately after one local snapshot. It never sleeps or
contacts the seller. It sets the SQLite busy timeout to zero. A locked or
missing journal raises `Hold`. Handle the exception as unresolved. Storage and
OS scheduling can still cause delays. Enforce the waiting caller's time limit
in the host too, including a fresh check before any action.

`local_state` is the stored state. For example, it can stay `in_flight` after
the decision changes to `stop_unresolved`. The raw plan deadline still
governs the original worker. A shorter wait stops only this caller. An
in-flight worker with the original ticket can still record a late result.
The caller owns its cutoff. Starting a new wait with a different cutoff
cannot prove anything about the old wait.

The time fields ending in `_ns` are decimal strings of UTC nanoseconds.
Parse them as integers. `review_at_ns` is null unless there is a delayed
review before the cutoff. `recorded_ns` is the journal's local transition
timestamp. `observed_ns` is sampled after reading the snapshot. A result
written earlier may first be seen after the deadline. Neither time attests
seller receipt, a network send, payment or durable delivery.

The read limit and reservation count are local. No remaining seller
allowance is inferred. All three authorization flags remain false.

## When several workers wake together

Use `inspect` for workers that need only the last committed state. It reads
the journal identity and order in one read-only transaction. These readers
can run together while another connection holds a reserved write lock.
An exclusive lock or a database needing recovery can still cause a hold.
Never replace the database or treat an unavailable read as a missing order.

A `waiting` snapshot can overlap a claim that has yet to commit. Recheck the
transport and use `claim` immediately before the read. If the winner stops
after claiming, an `in_flight` observation remains unresolved. No other
worker can infer that the status request was never sent.

## Running with other workers

1. Provision once in a private directory on reliable local storage. Keep the
   returned identity separately. Share that exact file and pin with all
   cooperating workers. Never create a fresh journal to resolve a missing file.
2. Use a stable private order label from before submission. Bind the lookup to
   the authenticated caller, seller, exact read-only method and destination,
   task ID and original terms. Pass high-entropy bytes or keyed digests of a
   consistent encoding. Keep credentials, response data and URLs elsewhere.
   A lookup belongs to one order. For multiple items under a shared status
   route, track the batch once and verify each expected item separately.
3. Call `watch` once. Use UTC seconds for `deadline` and whole seconds for
   `min_interval` and `initial_wait`. Honour the original seller delay too.
   A new plan for the same identity or binding is refused.
4. Before each claim, verify policy and access independently. A status URL
   from a response is untrusted. Confirm the expected seller, route, caller,
   task, and zero charge. Set each flag from the effective transport and policy.
   The library cannot inspect your client. Use a plain client with redirects,
   automatic payment and automatic retries disabled. Check authority and the
   deadline again immediately before I/O. A ticket is local and single use.
5. Record the outcome once. Only an explicitly pending, correctly bound result
   can schedule another check. Pass the full remaining `Retry-After` rounded
   up to seconds, or zero if absent. Use `inconclusive` for malformed or
   untrusted responses, an unrecognised delay, a timeout or a missing record.
   Hold on any exception.
6. A 402 becomes `payment_required`. Use `redirect`, `conflict` or `failed`
   for those conditions. Use `verified_result` only after independently
   verifying and saving the requested output. These states end polling.
   Track payment settlement and actual job execution independently.

The read budget is consumed on claim, including if the worker dies. A crash
can leave the order `in_flight` indefinitely. No other worker takes over based
on elapsed time. Resolve that case using existing authoritative records. The
journal needs a trustworthy clock and intact storage. It cannot coordinate
separate hosts, prevent file rollback, force a worker to comply, prove a seller
performed work, or stop a transport configured to send money.
