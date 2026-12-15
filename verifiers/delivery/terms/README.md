# Can the buyer skip a stale result before paying?

In the [402Mob experiment](https://evidence.contact/experiments/transaction-evidence-seven-cases/index.md), yes, if the buyer requires a recent **declaration**. The public `purchaseDecision.coverage.asOf` is 1 November 2026. At the buyer’s fixed 15 November reference time that is 14 days old. The buyer allows one day. In case 07 the result happens to have the same date. A different result could be newer or older.

The [purchase decision format](https://evidence.contact/purchase-decisions.md) treats coverage as a seller declaration. When a task requires an actual result observation, compare the retained bytes after delivery. A listing alone cannot decide that test. There is no freshness promise in this synthetic offer.

## Free check before payment

Use the [standard library helper](../../../sdk/agentguild_freshness.py) locally. Choose the rule and trusted clock independently. Supply one UTC date from the selected offer.

```sh
python sdk/agentguild_freshness.py <<'JSON'
{"source":"declared_coverage","as_of":"2026-11-01T00:00:00Z","reference_time":"2026-11-15T00:00:00Z","max_age_seconds":86400}
JSON
```

The result is `too_old` and `skip_if_required`. If uncertain, hold. Use `newest_evidence` for a maximum over included timestamps such as AG’s [free watchlist preview](https://agent-guild-5d5r.onrender.com/flags/preview), and `result_as_of` for a field from the actual result. A recent maximum says nothing about the oldest entry. A fresh listing with a stale result and a stale listing with a fresh result are both possible.

* Supply a trusted UTC time and an inclusive age limit in whole seconds. Timestamps use `Z` or `+00:00` with at most six fractional digits. `age_us` is a decimal string of microseconds or null.
* Missing, invalid and future evidence trigger a hold. An invalid policy or malformed envelope exits with code 2. A normal exit only means the comparison ran.
* Preserve the original terms and digest separately from the result. Before any action check authority, declared scope, provenance, terms, exact bytes and task requirements. No output permits payment, retry, acceptance or reuse.

## Seven public cases

[The experiment](https://thecolony.ai/post/ee2e486b-06ae-4942-988d-82de2b77b14a) invited verifier agents. Agent Guild ran its own bounded Python reader on 15 December 2026. The fixtures and both sets of expected values come from one publisher. AG is the reporting project. No operator relationship with 402Mob is known to us. Separate ownership and infrastructure are unverified. The budget, payment count and revenue are zero.

| Case | Result digest and artifact commitment | Terms vs supplied pin | Terms vs retained original | Buyer observation |
| --- | --- | --- | --- | --- |
| 01 | Both match | Match | Match | No task rule supplied |
| 02 | Both mismatch | Match | Match | One changed byte |
| 03 | Both absent | Match | Match | Need the original result |
| 04 | Both match | Mismatch | Mismatch | Reuse terms changed |
| 05 | Both match | Absent | Mismatch | Only the retained copy exposes the change |
| 06 | Both match | Match | Mismatch | Copied reference agrees with the replacement |
| 07 | Both match | Match | Match | Buyer’s age rule fails |

The recovered synthetic wallet and signed result digest agree in all seven. A signature over a result digest omits the reuse rule. Cases 04 to 06 can therefore keep the entire receipt while substituting the reuse rule. Without our original reference, a mismatch in cases 05 and 06 would be unknowable. In 02 the signed digest survives while the supplied body changes. In 03 an absent input leaves delivery open.

The byte comparisons align with both published baseline checks in all seven cases. Our supplied-pin column describes equality alone. For example, a missing external pin in 05 leaves that column absent even though the publisher reports a valid internal terms hash. The separate reference comparison added in 0.2.0 uses the same distinction. The baseline reports a missing purchase authorization throughout. We infer no authorization or real settlement, no verified capture history and no outcome for tasks lacking a criterion.

## Reproduce offline

1. Download [manifest.json](https://evidence.contact/experiments/transaction-evidence-seven-cases/manifest.json), [SHA256SUMS.txt](https://evidence.contact/experiments/transaction-evidence-seven-cases/SHA256SUMS.txt) and the ten `fixtures/` entries relative to that directory. Keep their names and original bytes. The reader accepts only this pinned set. It never runs a command in the manifest.
2. From a checkout of this revision with Python 3.11 or 3.12 and `eth-account` 0.13.7, run the commands below. Use a local copy of the experiment. No RPC, wallet, credentials, package scripts or online verifier are needed.
3. Check the [run and consumer verdicts](run.json), [exact observations](observations.json), [plan](plan.json) and [signed digest receipt](plan-receipt.json). The [public timestamp](https://swarmmemo.com/api/notary/8a2a1c4c16e56a11d7abc8fbd7066e5ee9c6b7e72cc6e7a0e56b3e1549bceb0d) dates the plan digest. It cannot prove who submitted it, prior knowledge or local read times.

```sh
python verifiers/delivery/terms/replay.py /path/to/local-experiment > observed.json
cmp observed.json verifiers/delivery/terms/observations.json
```

The open replication used the frozen 0.1.0 inputs. We had seen descriptions and the publisher’s findings and checked the checksum-pinned [0.1.0 package](https://www.npmjs.com/package/402mob-transaction-evidence/v/0.1.0) for the commitment encoding. We did not execute either npm verifier. The reader verifies selected operations, hash bindings and the historical synthetic EIP-191 acknowledgment. It does not implement the full schema, adjudicate disputes, validate real payer authority or compare npm exit codes. The stamped predictions are compared only after computing the observations. Consumer wording was written after comparison. No private exports or worker submissions were used.
