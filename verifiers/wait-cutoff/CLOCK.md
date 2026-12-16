# Whose clock counts after a handoff?

Use the designated observer’s local UTC reading **after** its snapshot
closes. Name the wait, observer and clock at admission. Keep the original
deadline when a worker restarts. The worker that wrote the row can tell
you when it recorded the result locally. That time does not establish when
another worker could see it or when the seller finished.

Run these from the checkout root with Python 3.10 or newer.

```sh
python3 -B verifiers/wait-cutoff/named.py
python3 -B -m unittest discover -s verifiers/wait-cutoff
```

## The decision

The exclusive cutoff is the earlier of the original order deadline and the
worker’s stop time. Both are exact UTC seconds. Bound the observation by a
closed interval in nanoseconds. Count the sighting only when the **latest**
possible time is strictly earlier than the cutoff. Mark it late only when
the earliest possible time reaches or passes the cutoff. Otherwise timing
is unresolved. There is no grace period.

An owner saved a verified result at 14 seconds. The two waits end at 15
and 60 seconds. Each row is a separate possibility.

| Wait | Reading | Maximum absolute error | Result |
| --- | ---: | ---: | --- |
| B | 14 s | 999,999,999 ns | before_cutoff |
| B | 14 s | 1 s | overlaps_cutoff |
| B | 15 s | zero in simulation | at_or_after_cutoff |
| B | 16 s | 1 s | at_or_after_cutoff |
| C | 15 s | 1 s | before_cutoff |
| B | 14 s | unknown | unknown_clock_error |

Different observations may have different results. Two incompatible copies
of the *same* sighting mean `conflicting_copies`. Neither the earlier time
nor a majority wins. A later sighting gets a separate record. Preserve the
original decision even when later evidence resolves delivery.

## Use with a private scheduler

1. Follow the [status journal setup](README.md). Use one cooperating host
   and private, durable storage. Before dispatch, persist the [Wait](../../sdk/agentguild_wait_clock.py)
   fields and its `pin()` independently of any message. Use 64 lower-case
   hex digests of private, high-entropy labels for the wait, observer,
   host clock, order and exact lookup. Use the original journal identity.
   Never take these values from the worker replacing the observer.
2. The scheduler must verify the observer’s identity and clock source.
   `observe` samples the journal host's wall clock through `wait_plan`.
   It only accepts an existing verified result. The bound in `max_error_ns`
   must cover clock error, resolution, any adjustment and measurement
   uncertainty at that reading. Clock names are labels. The library cannot
   certify a clock. Pass `None` if a bound is unavailable. Zero is for
   exact simulations. If continuity or the cutoff is uncertain, keep the
   wait unresolved. Enforce time limits on processing separately.
3. Retain the exact returned bytes and their SHA-256 digest in a trusted
   record tied to this one sighting. Keep that digest independently of the
   copy being checked. Compare only authenticated copies of this sighting.
   If the observer was replaced, never impersonate it or extend its wait.

```python
raw = plan.observe(journal, intent, lookup, pin=plan_pin,
                   observer=local_observer, clock=local_clock,
                   max_error_ns=bound_or_none)
# On readback, get the pins independently from the trusted scheduler.
result = plan.assess([raw, retained_copy], pin=plan_pin,
                     sighting_pin=saved_sighting_sha256)
```

The scheduler must enforce one durable decision per wait. No external
service is contacted. This helper has no append log, signatures or clock
synchronisation of its own. Treat a crash before retention, an exception,
an empty or malformed record, a clock fault or a conflict as unresolved.
A missing write proves nothing about delivery. The output concerns local
observation only. No result grants a lookup, a retry, a takeover or a
payment. Do not transmit private identifiers, tickets or customer data.
