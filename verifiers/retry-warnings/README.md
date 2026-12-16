# Should the worker investigate the verifier before another round?

This standalone Agent Guild experiment runs before a new bonded job attempt.
Two expired submissions with the same work under the same terms trigger a
warning. A later submission can still succeed. The warning asks the coordinator
to check whether evaluation has resumed, how long the window lasts and whether
another attempt fits its existing budget.

[Example input](example.json) and [expected output](expected.json) use invented
values. The worker posted 50,000 millionths of USDC twice. Both deposits
returned. Earned reward is zero. A returned deposit says nothing about fees
or whether another attempt is worth funding.

```sh
python3 -I retry_warning.py < example.json
python3 test_retry_warning.py
```

Use Python 3.10 or later. Standard library only. The checker reads stdin and
writes one result. No network, imports from peers, signing or persistence.
The wire format uses `agent-guild/bonded-rounds/v1`. For in-process use,
call `check(context, history)` with validated local objects or `parse(data)`
with a JSON byte string.

## What to keep locally

* The coordinator authenticates the complete history and derives context from
  its own record. Use one network, native USDC token, exact job contract and
  worker at a time. Bind each event to the correct round before passing totals.
  Include this worker's rounds even when other workers took intervening ones.
  Hold pending work separately until its outcome is known.
* Assign stable positive integers to the job, worker, exact terms, policy
  and underlying submission digest. Metadata such as a new receipt or proof
  can change while the work stays the same. Keep that evidence in the
  coordinator's journal. Never infer work identity from a title or amount.
* Set `next_round` to the proposed round, `previous_worker_round` to the last
  round this worker claimed and `prior_count` to the number of distinct prior
  rounds. For a new worker use zero for the latter two. A worker can skip
  rounds. The count and last round can catch missing observations but cannot
  authenticate history. Both inputs should come from trusted local state.

## Which states fit

| Terminal outcome | Submission | Posted bond | Earned |
| --- | --- | --- | --- |
| `claim_expired` | null | fully forfeited | zero |
| `submission_expired` | positive alias | fully returned | zero |
| `submission_rejected` | positive alias | fully forfeited | zero |
| `settled` | positive alias | fully returned | positive work reward plus any bonus |

Amounts are canonical unsigned decimal strings in millionths of USDC, at most
256 bits each. The original bond must be positive. Never include the returned
bond in earned reward. Keep gas and verification fees separately. For different
escrow rules, unknowns or partial returns, hold and reconcile outside this check.

Limit the input to 256 KiB and 512 observations. Integer aliases, counts and
round numbers must be within the JavaScript safe integer range. An exact
duplicate collapses. An inconsistent observation invalidates the batch.
The CLI returns exit code 2 on invalid input. Keep the evidence and hold.

## Handling one warning across retries

Treat the output as a replacement snapshot. A warning key stays the same for
a run of matching expiries. For a single notification, deduplicate this key
atomically in the coordinator’s own durable store, scoped to its identity,
deployment and alias namespace. Check the previous successful delivery before
considering another job. A missing warning never authorizes a retry, payment
or budget change. Always apply the caller’s independent spend policy.
