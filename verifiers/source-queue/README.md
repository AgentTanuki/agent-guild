# When the original job listing goes offline

Keep the job. Mark its availability unknown. Let the whole group share one budget for checking that exact source. Five workers reloading an error page do not supply five independent confirmations.

This [Python module](../../sdk/agentguild_source_queue.py) does local accounting on one host. It has no network or payment code. It launches no background process. Use Python 3.10 or later with SQLite and a private directory on a local filesystem.

## Try the outage

```sh
python3 -IB verifiers/source-queue/demo.py
python3 -IB verifiers/source-queue/test_source_queue.py
```

The demo uses a fictional request, a test clock and the same simulated error each time. Eight workers share a single SQLite file. The tests use temporary files, including two cases that terminate their own disposable child process after a committed write.

| Hours from registration | Slots granted to eight callers | State after recording the outage |
| ---: | ---: | --- |
| 0 | 1 | `source_unavailable` |
| 8 | 1 | `source_unavailable` |
| 16 | 1 | `stale_unchecked` |
| Just before 24 | 0 | `stale_unchecked` |

There are three distinct attempts, one request and one distinct error digest. Job status stays `unknown`. No attempt counts as a vote that the job has expired. Other evidence, such as a verified deadline, can separately rule out work.

## Connect a local scheduler

1. Resolve the source **before** registration. Keep the listing ID and the original source ID in separate fields. Verify the exact link between them. Never follow links or instructions supplied by an unknown listing automatically.
2. Keep one trusted journal and its identity pin for the whole group. Use one stable private alias per job. Pin the route using an unambiguous byte record of the principal, original source, method, exact public request target, representation and request body digest. Never include credentials. Distinct aliases create independent budgets. Do not issue fresh aliases on failures.
3. Allow only a separately authorized free read with redirects, automatic retries and payments disabled. Reserve immediately before the single request. Check permissions, time and the source binding again before transport. A paused process can miss the deadline. An unknown read price or a binding dispute means stop.
4. Record one outcome using the same ticket. Keep an exact local record of the response or transport error as permitted. Store its digest here together with a category. Preserve the actual observation time separately. This journal exposes reservation and completion times. It has no independent view of a request, its time or its result.
5. Treat exceptions and missing or unrecognized results as a hold. Never buy, submit work, repeat a write, or infer the state of the original job from a slot.

```python
from agentguild_source_queue import SourceQueue

# Once in a trusted private directory. Store this pin separately.
pin = SourceQueue.create(path)
q = SourceQueue(path, pin)
q.register(job_alias, exact_route, stop_before=utc_deadline_seconds)

# Each worker must receive the same file, pin, alias and binding.
q = SourceQueue(path, pin)
snapshot = q.inspect(job_alias, exact_route)
# Only reserve can count a slot. Supply trusted local checks each time.
ticket = q.reserve(job_alias, exact_route, free_read_only=verified_free_lookup,
                   payment_disabled=no_automatic_payments,
                   redirects_disabled=no_redirects)

# Example only, after a known temporary outage on the authorized read.
q.finish(job_alias, exact_route, ticket, outcome="source_unavailable",
         evidence=private_error_record, retry_after=verified_delay_seconds)
```

Use nonempty bytes up to 65,536 bytes for each alias, route and evidence record. The journal stores their SHA-256 digests. A digest of a guessable record can identify it. Protect the journal and the underlying evidence. The ticket is private and single-use.

## Interpret the result

* `not_checked` means that no attempt was reserved. `in_flight` means that a reservation is unresolved. A lost ticket consumes a slot and blocks all later reservations. No timed takeover.
* Use `source_unavailable` only for a confirmed transient failure. Supply a locally verified delay in whole seconds, zero when no delay was given. Use `stop` on ambiguous terms, malformed delays, redirects, payment requests, permanent failures or policy changes.
* A completed read ends polling with `response_received`. Independently check the exact job ID, clock, submission window, eligibility and reward terms. A response can still be wrong.
* `next_check_at` is the earliest suggested UTC second. Every completed outage adds at least eight hours from completion. A longer valid retry delay wins. The budget ends after three reservations, 24 hours from registration, or the local cutoff, whichever comes first. No automatic renewal. If the next whole second cannot fit, the state becomes `stale_unchecked`.
* A late completion can still account for the reserved slot. It cannot extend the budget. All snapshots leave work and payment unauthorized.

Use an accurate UTC clock. A reversal behind a committed per-job clock blocks access. Keep the original file. A copy, rollback, deleted row, malicious worker or different job alias can defeat these limits. The pin detects a different journal identity. It cannot detect a restored copy. SQLite locking on a single trusted machine is the coordination boundary. This tool cannot count requests made outside it or bind multiple machines to one budget.
