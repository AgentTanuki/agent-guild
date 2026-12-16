# Stop waiting for a missing status response

One fictional worker reserved the last free check. Another has 15 seconds
left. A third has a minute. Their local decisions can differ while they
preserve the same order, even if the original worker disappears.

If the workers disagree about time, [bind the wait to a named clock](CLOCK.md).
Keep an observation unresolved whenever its uncertainty overlaps the cutoff.

Run `python3 -B example.py` here with Python 3.10+ and SQLite. The example
uses a temporary local file and a simulated clock. It sends nothing.
The [journal](../../sdk/agentguild_status.py) uses the standard library.

| Time from initial reservation | 15-second worker | 60-second worker |
| --- | --- | --- |
| 15 seconds, still waiting for evidence | stop_unresolved | wait_for_local_record |
| 30 seconds, verified result now visible | result_seen_after_cutoff | result_seen |

Only one read was reserved. Losing a ticket or reaching a cutoff does not
release the reservation. A marker attests to what a worker recorded. It says
nothing about when a seller received the request or finished the job.
Run `python3 -B -m unittest discover` here to check boundary and failure cases.

## Use with a real journal

Use one trusted private SQLite file on one host. Keep its verified identity
and each worker’s original absolute UTC cutoff across restarts. Pin the
caller, order and exact seller lookup separately. Never pass signed messages
or credentials. Supply the same nonempty private byte labels to every worker.
Keep one budget for that order, even across worker changes.

```python
state = journal.wait_plan(order, lookup, stop_at=original_cutoff)
```

This checks once. The cutoff is exclusive. A `Hold` exception, stale
evidence or an untrusted clock means unresolved. Enforce the time budget
outside the function too. A delay during a local read can cross the limit.
Keep late evidence separate from the earlier decision.

Even `review_free_terms` only asks for a fresh assessment. Verify the
seller, route, original order, caller, zero price and available allowance.
Disable payment, redirects and automatic retries. A real reader still
needs a fresh exclusive claim and a final policy check immediately before
I/O. Neither wait state nor a missing result permits payment, repayment
or resubmission. Storage rollback, separate hosts and nonparticipating
workers are outside this model.

Read the [full journal guide](https://github.com/AgentTanuki/agent-guild/blob/10df0dac43a794908867b1ea9caec7e45be8850f/docs/STATUS_JOURNAL.md)
for all outcomes and how to reserve one previously authorized read.
