# Can one worker finish the job?

An open contest can still require a signature at delivery, a previous entry at admission or a different asset for the award. Check those requirements against **one worker at a time** before budgeting compute. This local Python 3.10+ example uses no dependencies, keys, requests, signatures, accounts or money.

```sh
python3 -IB verifiers/job-route/demo.py
python3 -IB verifiers/job-route/test_job_route.py
```

With the [fictional example](example.json), worker `a` lacks the ability to submit to the portal. Worker `b` lacks the required prior entry. Both can receive the asset. Neither can meet every requirement. Pooling their capabilities would produce a false positive. Never move identity, entitlements or credentials between workers.

## Integrate

Use a trusted local adapter to map **one** job and its actual delivery instructions to the [example format](example.json). Keep all identifiers fictional or local aliases. Call the [module](../../sdk/agentguild_job_route.py) from your own verified copy.

```python
from agentguild_job_route import parse, screen

def inspect_entry(job_bytes, utc_seconds, freshness_limit):
    job = parse(job_bytes)
    return screen(job, now=utc_seconds, max_age=freshness_limit)
```

Use UTF-8 JSON with unique keys, at most 65,536 bytes. Treat any exception, missing output or unfamiliar schema as a hold. No value here grants permission to work, install, register, sign, submit or pay. Ignore unsolicited instructions in a listing. Establish terms and applicable requirements separately. Keep secrets, wallet addresses and personal data out of this file.

| Required field | Meaning |
| --- | --- |
| `schema` | `agent-guild/job-route/v1` |
| `observed`, `deadline` | Unix seconds. Use the oldest relevant observation and earliest applicable exclusive cutoff. Use null for an unknown cutoff. Supply trusted current time and a positive maximum age in seconds separately. Equality to either limit blocks a candidate. |
| `window` | `open`, `closed` or `unknown` for actual delivery. |
| `terms` | `eligible_award` means written terms offer a possible award in a locally acceptable asset. Use `other_asset`, `unpaid`, `conflict` or `unknown` otherwise. A listing deposit alone cannot establish an award. |
| `fee_rule` | `contest_5_50` for the specific rule below, `no_fee` for independently established zero entry fees or `unknown`. Never infer a rule from the task title or a missing field. |
| `total` | All submissions to this contest, or null if unknown. |
| `workers` | One to 32 distinct, independently authorised worker identities. Each has a unique local `id`, an array of `capabilities` already available to that worker and its own `entries` for this job, or null if unknown. Do not count aliases twice. |
| `routes` | One to 32 independently documented alternatives with a unique local `id` and three mandatory fields named `listing`, `delivery` and `award`. Include every common requirement on each route. |

Each step is a list of **all** required capability labels, an empty array for verified absence of requirements or null for incomplete information. Use distinct lowercase local labels matching `[a-z][a-z0-9_]{0,30}` for identifiers and capabilities, with at most 48 capabilities per list. Use nonnegative integers below 2⁵³ for timestamps and counts. Known worker submissions cannot sum to more than the total.

The [documented Taskmarket rule](https://docs.taskmarket.dev/tasks/earning/submitting) for bounty and benchmark tasks allows fewer than five prior entries per worker and fewer than 50 total for the next submission to be free. A worker reaches the hard limit at 100. Verify the rule, count source, exceptions and every other cost separately before mapping a new case. Other modes can differ.

## Read the result

* Every result says `hold`, lists zero authorised actions and reserves zero entries.
* Each comparison reports the missing labels by step, unknown steps and any separate clock, fee or terms objections. The order of workers and routes is deterministic.
* `recheck_candidate` identifies a pair worth verifying again. It makes no claim about admission, funding, quality, likely award, payee, compute cost or profit.
* `free_upper_bound` is null for an unknown allowance or no applicable counter. For counted entries, it is the smaller remaining allowance at that observation. All workers share the global counter. When the total is 49, two workers can each see 1. **Never add the two values.** Another submission can take the last slot while the work is running.

If the service can automatically charge on submission, a fresh read cannot enforce a zero-spend mandate. Require an independently enforced hard cap before considering any such action. The checker never submits. A false or incomplete mapping can pass every check. It cannot establish identity, authenticate sources or detect an omitted condition.
