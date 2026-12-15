# Can one replacement worker recover the result?

[Local reader](../../sdk/agentguild_recovery_coverage.py) · [Input schema](input.schema.json) · [Invented test](split.json) · [Four cases](example.py) · [Exhaustive check](sweep.py)

A buyer disappears. Worker 1 can see the job’s status. Worker 2 can present the proof required to receive the result. Neither has both permissions. A coordinator that combines the two answers will plan a recovery it cannot complete with a single worker.

Use this experimental **offline** check to screen a proposed purchase or plan a handoff without transferring credentials. It tests one particular path requiring status and retrieval by the same worker. If a protocol deliberately splits duties between agents, verify the separate handoff process. This check does not model that process.

## Try a case

Use Python 3.10 or later with a reviewed local copy. No dependencies, account, credential, service call or payment. From the repository root run

```sh
python3 verifiers/recovery-coverage/example.py
python3 -m unittest discover -s verifiers/recovery-coverage
python3 verifiers/recovery-coverage/sweep.py
```

| Input | Expected state | Workers covering both stages | Any one worker can disappear |
| --- | --- | --- | --- |
| split | `split_access` | none | no |
| both | `multiple_workers` | 1 and 2 | yes |
| expiry | `single_worker` | 1 | no |
| worker_lost | `incomplete` | none | no |

The example starts at second 100 with two seconds of clock uncertainty and a hard 20-second budget for the whole chain. Access must start by second 98 and extend **past** second 122. The second worker fails when its result permission expires at exactly 122. Disabling the first worker then removes the last working path.

## What to check privately

1. Pin one exact order, seller, caller, network, route pair, version and set of terms in private storage. Bind the scope number to that whole record. Bind the principal number to the authenticated buyer. Use distinct, stable numbers for the workers in this snapshot. Keep private data, credentials, request bodies, wallet addresses and URLs out of the input. Use a trusted verifier as the only source of these records. Reject duplicate fields in JSON before parsing.
2. Set `locator` from verified facts. A retained task ID or caller key must identify the original job. A pointer alone still needs local evidence of access to both routes. For an entire response that vanished, model exactly what the survivor would retain. Use `missing` when it would lack the only copy of a required ID. Use `resubmit` when the only way to find a job requires replaying a submission. Both block this read-only path.
3. Each stage needs a verified, read-only, **zero-cost** route. Check the binding, total fee, original caller, target, transport, clock and seller restrictions. A session waiver for status need not cover delivery. Use `unknown` when price or method is unverified. A payment-only capability or resubmission never qualifies. Recheck the exact read using the worker's existing authority. The helper cannot grant permission, sign anything or disable automatic payment and redirects for you.
4. Give each worker an independent status and result assessment. Use `null` for no assessment. Use `verified` only for evidence bound to that worker, stage, scope, principal and method. Even a public read requires a verified local path. A method such as `wallet_message` means the exact proof is separately available, permitted and safe for that worker. A wallet able to pay cannot automatically perform this step. Never share keys, grant a generic signing power or import a proof from another worker. For alternative methods test complete paths separately.
5. Use integer UTC seconds in real profiles. Allow for uncertainty, backoff, seller delays, timeouts and processing. Use the earliest applicable end for each stage. Use a bounded horizon and set `bound` false where terms are missing. Model the price and access after handoff. Never assume the first response is already stored before purchase.
6. Set `outcome` using the actual result contract. A successful HTTP response can still mean the job failed. Already delivered, unavailable and conflicting evidence stop this path. Failed or expired access says nothing about whether a transfer settled or a refund is due.

```python
from sdk.agentguild_recovery_coverage import assess

report = assess(private_snapshot)
if report["state"] != "hold":
    potential_backups = report["complete_workers"]
```

A hold suppresses coverage. The stages' lists describe permissions separately. Only their intersection contains possible readers. An agent must still verify the actual result and payment. If both phases return content in one read, check each permission before using it. The flag for one worker loss assumes the other workers and evidence remain valid. Shared dependencies can fail together. One operation still needs just one owner. Do not start multiple polls or treat a plan as authorization.

## Why this matters

[BlockRun’s recovery guide](https://blockrun.ai/docs/api-reference/agent-wallet-integration) describes search jobs for which the original pointer and the right to access content are separate. [Bitrefill’s payment reference](https://github.com/bitrefill/agents/blob/bf3fc7126ccfc3145e9eecdfc7df1378b421cf85/skills/bitrefill/references/touchpoints/x402.md) distinguishes the cost of checking status from access to a purchased item. [AX1’s guide](https://console.ax1.vc/agents.md) describes a saved free link and a different path after complete response loss. Recheck current terms. The fixtures are fictional. None of these providers has endorsed the check.

The [purchase guide](../../docs/PURCHASE_RECOVERY.md) covers settlement and delivery triage. Keep the full coverage snapshot local. Use the [existing journal](../../docs/STATUS_JOURNAL.md) to coordinate a verified free status read among workers sharing a trusted database. No example or synthetic result belongs in real outcome feedback.
