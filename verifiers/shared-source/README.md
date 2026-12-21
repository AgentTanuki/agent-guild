# Did two orders share one transfer?

Use this offline checker when a single payment can cover more than one job. It answers whether **both** selected jobs received at least one integer unit from the same transfer. It also tells you when a yes-or-no disclosure is enough to finish the check. No account, network or wallet is needed.

**Before asking anyone**, [preview both answers](DISCLOSURE.md). A single yes or no can reveal the exact amount another job received. The [machine description for this preview](disclosure-service.json) uses the same inputs. Keep the output local.

**If the question is equality**, [look for missing values](EQUALITY.md) before asking. Two unchanged endpoints can hide a gap, and two individually unchanged jobs can lose a combination. [Machine instructions](equality-service.json).

## Run locally

From this directory in a reviewed checkout, use Python 3.10 or later. The only dependencies are in the standard library.

```sh
python3 -IB check.py < example.json
python3 -IB check.py < after-two.json
python3 -IB check.py < confirmed.json
python3 -IB check.py --preview < disclosure.json
python3 -IB test_check.py
python3 -IB test_disclosure.py
```

A caller can discover the [machine description](service.json) and check the [input structure](request.schema.json). Send one UTF-8 JSON document on stdin, at most 131,072 bytes. Read one JSON object on stdout. Exit 0 means the request was evaluated. Exit 2 means it was rejected. Hold on any error or unexpected output. All outcomes leave authority to retry, pay or mark work complete with the caller’s separate policy.

## Example with synthetic orders

Orders A, B and C need 5, 6 and 4 units. Transfers X, Y and Z contain 4, 6 and 5. We want to know whether both A and B receive some of Y.

| Known about A’s share of Y | Result | Additional evidence sufficient |
| --- | --- | --- |
| Zero | `cannot_share` | None |
| One unit | `forced_shared` | None. C takes at most four, so B must take at least one. |
| Two through five units | `unresolved` | One bit from a trusted source saying whether B received anything from Y |

The [first example](example.json) starts with totals alone. The [second](after-two.json) supplies A’s share of two units. The [third](confirmed.json) adds the one-bit answer for B. Change that bit to false and the result becomes `cannot_share`. There is no need to send full settlement details to a third party.

## When this model applies

* Include all orders and all transfers in one closed batch and one exact unit. Use nonnegative integers. The two totals must agree.
* Every order must be eligible for every transfer. An order can be split, as can a transfer. There are no fees, priority rules, locked links, minimum lots or other constraints apart from the supplied totals and reports on the one selected transfer. Stop if these assumptions fail.
* Use opaque local identifiers. Keep secrets, personal details and the real mapping outside the files. A hash alone provides no confidentiality for a guessable identifier.
* Check that every source is entitled to state the fact and that all evidence covers the same final revision. The checker cannot verify identity, settlement, delivery, authorisation or entitlement. No result moves money.

## Request and response

1. Set `batch_sha256` to the lowercase SHA-256 digest of the independently protected batch record, including its revision, asset, unit and ordered mappings. Set `model` to `complete_integer_split`. Use 2 to 128 order keys and 1 to 128 transfer keys. A key starts with an uppercase ASCII letter followed by up to seven uppercase ASCII letters or digits. Write each amount as a canonical decimal **string** of at most 78 digits. A single zero is valid. Set `source` to the transfer of interest and `pair` to two distinct order keys.
2. Start with `reports` set to an empty array. Verify the question against your original record and protect the returned `question_sha256`. Bind any subsequent answers to that exact question. The digest is SHA-256 of the compact JSON object with fields `protocol` and `question`, sorted keys throughout, no whitespace and ASCII bytes. Use the protocol from [service.json](service.json), with the pair sorted alphabetically. The hash pins the question. It cannot authenticate its author.
3. If `decision` is `forced_shared` or `cannot_share`, the answer holds for every feasible allocation under these assumptions. Stop. If `unresolved`, both answers remain possible. Each entry in `feasible` gives the exact inclusive range for that order on this transfer. Individual possibilities can depend on one another.
4. Use evidence you already have first. If allowed and needed, the entries in `positive_probes` are sufficient yes-or-no checks, in either order. A negative answer settles the question. Stop as soon as the decision is determined. `max_positive_probes` counts these checks only. A trusted coordinator might already know the joint answer. `if_exact` shows the effect of a single exact reading instead. Each inclusive interval gives the decision and, if still open, the other order to ask about. The tool neither assumes equal likelihood nor recommends a purchase.
5. Keep the original question and append independently verified reports, up to 512. Each needs the original `question_sha256`, an `order` and exactly one of `units` (a decimal string) or `positive` (a boolean). All reports concern the selected transfer. Reports can cover other orders in the batch. Repeated compatible observations intersect without double-counting. `constraints_sha256` binds the question digest and resulting per-order bounds before propagating the sum. It is insensitive to report order and redundant copies. Retain the evidence and prior result separately. The stateless checker cannot detect an omitted report or a dishonest answer.
6. Treat `rejected` as no decision. Fix a malformed input or find the contradictory source. Do not discard an inconvenient report, silently change scope, or substitute a zero for missing data. Duplicate JSON keys, unknown fields and numeric JSON literals are refused.

## Why this works

Keep just the selected column. Each entry has a lower and upper bound, and the column must sum to the transfer total. A vector of integers within those bounds can be completed to a whole table. Subtract that column from each order and fill the other transfers successively from the remaining orders. The residual totals agree and every remaining connection is allowed. This is why constraints on other transfers are outside this model.

The lowest possible entry is the larger of its lower bound and the transfer total less the other upper bounds. The highest is the smaller of its upper bound and the total less the other lower bounds. Both positive minima force sharing. To see if sharing is possible, raise both lower bounds to at least one **together** and check feasibility again. For example, if a transfer has only one unit, either of two orders might get it. They cannot share it.

With one exact amount, the other order’s positivity can change only when its remaining capacity or its required contribution crosses zero. The checker splits at those boundaries. For the original decision mode, work after parsing depends on the number of rows, transfers and reports, independent of the number of possible tables.

The tests enumerate the 195 complete tables in the example, cross-check each permitted follow-up and exhaust all 5,005 nonnegative three-by-three tables of totals zero through six. A separate reachable-sums calculation checks 2,500 batches of two to nine orders with combinations of exact and yes-or-no reports. The fixtures are fictional. The result concerns a mathematical possibility, never a receipt of funds.
