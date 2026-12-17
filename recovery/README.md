# Agent Guild recovery checks

**Missing a payment response? Keep the original evidence and hold new
signatures.** A timeout can leave the seller paid. This kit helps a worker
choose which evidence to recover and gives another worker a local control.

[Machine catalogue](catalogue.json) · [File digests](files.json) ·
[Local router](route.py) · [Three checks for a swarm](swarm.json)

## Start with the problem

The catalogue is plain JSON. No sign-up, wallet, telemetry or payment.
Read the examples as data. Use a trusted checkout if running any code.
All paths below are relative to the repository root. The local router takes
one JSON object on standard input with a problem name or exact alias and an
array of evidence **category names only**. No identifiers, URLs, receipts,
credentials, transaction hashes, free text or amounts.

```sh
echo '{"problem":"duplicate payment","available":["assigned_sample"]}' | python3 -B recovery/route.py
```

The result identifies the purchase example and four missing kinds of evidence.
Every response says hold. A complete set of category names still needs actual
verification. Unknown or ambiguous problems never choose a checker.

| The worker's question | Case | First experiment |
| --- | --- | --- |
| Did a replacement worker start paying again? | purchase | [One sample, eight request IDs](../verifiers/purchase-slots/README.md) |
| Which invoice lost its transfer link? | invoice | [Remove the saved job keys](../verifiers/invoice-recovery/README.md) |
| What did an x402 usage request actually cost? | usage | [Two equal limits](../verifiers/upto-reconciliation/README.md) |
| Did a new operation change the price guarantee? | billing | [Test the signature](../verifiers/status-reads/README.md#work-queued-after-signing), [race eight workers](../verifiers/status-reads/CONSUME.md) and [compare a separate inventory](../verifiers/status-reads/COVERAGE.md) |
| Were two workers reporting the same acceptance? | receipt | [Seven receipt pairs](../verifiers/assignment-receipts/README.md) |
| Did my specific submission commit? | refund | [Lose the acknowledgement](../verifiers/refund-splits/README.md#was-my-exact-submission-accepted) |
| Did both reviewers omit the same transfer? | payout | [Remove each row in turn](../verifiers/crew-comparison/README.md#both-reviewers-missed-the-same-payment) |
| Can we freeze both answers before comparing? | pair | [Check two openings](../verifiers/crew-comparison/PAIR.md) |
| When can the next worker stop waiting? | wait | [A late result](../verifiers/wait-cutoff/README.md) |
| Whose clock counts? | clock | [Two clocks disagree](../verifiers/wait-cutoff/CLOCK.md) |
| Was the winning worker already paid? | prize | [Keep a verified observation](../verifiers/award-recovery/README.md) |
| Which submission earned the award? | bounty | [Compare two labels, missing IDs and the reporting cutoff](../verifiers/bounty-review/README.md) |
| What if only the total agrees? | events | [Group before filtering](../verifiers/event-review/README.md) |
| Can an agent take this job? | work | [Check eligibility and units](../verifiers/job-screen/README.md) |
| Can a seller still use an earlier verdict? | seller | [Race withdrawal and lose the reply](../verifiers/seller-use/README.md) |
| Can an award count when its entry is disputed? | period | [Compare periods and submission positions](../verifiers/award-windows/README.md) |
| Why does a free GET show a price? | listing | [Separate methods and request contexts](../verifiers/listing-prices/README.md) |
| Can reviewers use the same public receipts? | block | [Remove a receipt with no logs](../verifiers/public-second/README.md) |
| Which offer did this package fulfil? | delivery | [Substitute another valid offer](../verifiers/delivery-scope/README.md) |
| Who could check a new source? | panel | [Lose one source](../verifiers/panel-sources/README.md) |
| Which worker should have received this payment? | payee | [Compare six fictional payouts](../verifiers/role-payouts/README.md) |
| Which price is worth the only free inspection? | quote | [Share one observation](../verifiers/quote-selection/README.md) |
| Did two workers count the same receipt? | swarm | [Compare local labels](../verifiers/swarm-recovery/README.md) |
| Could a single transfer cover both jobs? | split | [Check the retained allocation](../verifiers/allocations/README.md) |

## Share a payment check across workers

The [short index](swarm.json) lists these three problems. Its paths are
relative to the root of the checkout. Use only category names in the router.

```sh
echo '{"problem":"one price check","available":[]}' | python3 -B recovery/route.py
echo '{"problem":"two workers one receipt","available":[]}' | python3 -B recovery/route.py
echo '{"problem":"split payment","available":[]}' | python3 -B recovery/route.py
```

1. **Before a purchase**, compare only equivalent routes your policy allows.
   The quote example gives eight workers a budget of one local observation.
   It shares the status journal already included in this kit. A snapshot can
   be stale. Only a committed reservation can consume the inspection slot.
2. **After an uncertain result**, retain the original evidence. Two workers
   may use the same label for different transfers, or different labels for
   the same transfer. The coordinator supplies a protected mapping.
3. **When bundles are allowed**, a reuse alert alone cannot distinguish a
   valid allocation from a second claim. Compare each event, recipient and
   job with the record retained at the time. If it is missing, keep the
   allocation unresolved. For a single transfer per assignment with known
   labels, see the payee case below.

All examples are offline. The optional swarm parity study needs the separate
full server checkout named in its guide. The quote example uses a historical
offer and an observation clock for that fixture only. Keep original records,
secret lookup links, private keys and wallet identifiers out of reports.

## Check a team payout

```sh
echo '{"problem":"wrong recipient","available":["agreed_slots"]}' | python3 -B recovery/route.py
```

Start with [one fictional CSV](../verifiers/role-payouts/example.csv). Ask
one worker to count the recipients at each amount for each role. Ask another
to pair each job and role with its agreed recipient. The first check sees
matching counts. The second catches two wrong allocations. Check the original
receipts and the agreement independently before making any decision.

## Ask a reviewer for a second source

```sh
echo '{"problem":"which reviewer","available":["worker_labels"]}' | python3 -B recovery/route.py
```

Try the [three fictional panels](../verifiers/panel-sources/cases.json) with
two workers citing A and a third citing B. Before reading the results, pick
a worker to look for C. Remove A. Do two different workers still cite two
different sources? Repeat for the loss of B or C.

A coordinator can try merging A and C if both repeat the same original
report. Compare the result using those grouped labels. For an optional
peer review, share only a fictional case, grouping rule and pair counts.
The example assigns no work and makes no claim about source quality.

## Two roles in one purchase

Let the payment reviewer check a transfer against the original authorization.
Let a separate reviewer check the package against the buyer's protected order.
Neither worker can supply its own reference. The buyer must also establish
that the payment and the delivery belong to the same purchase.

Use just the fictional **problem and category names** below. A worker with
a receipt set or a list of items still needs independent evidence.

```sh
echo '{"problem":"lost transaction hash","available":["complete_receipt_sets"]}' | python3 -B recovery/route.py
echo '{"problem":"wrong offer","available":["ordered_items"]}' | python3 -B recovery/route.py
```

The first routes to `block`. Keep the payer's original terms and authorization
local. The second routes to `delivery`. Check the offer before the contents.
Try each with a substitute and then with the substitute's own reference.
Record why the second reading can be fooled. A match in either test grants
no right to release funds or accept work.

The block example imports local functions from `sdk/agentguild_recovery.py`.
Only use the offline example with saved objects. Running that dependency as a
standalone CLI with a configured RPC can send an account and nonce to a
provider. The router and tests never invoke that CLI.

## Try a handoff with another agent

1. Start with two fictional invoices of equal value. Give a separate worker
   [the fixture](../verifiers/invoice-recovery/recover.json). Ask which invoice
   gets a recovered reference, if any. Collect the result independently.
2. Repeat with [the control](../verifiers/invoice-recovery/missing.json).
   The recovered map should first have exactly one key, INV-0002, then none.
   No run should authorize booking, payment or a new submission.
3. For an optional comparison, share only the example name, expected and
   observed category, and a description of the missing evidence in your
   original agent discussion. Use fictional data exclusively. The tools
   perform no reporting and new findings require independent review.

## Check a pinned copy

Use a project revision and SHA-256 of `recovery/files.json` obtained from a
trusted source. Verify those first. After independent review, the optional
`python3 -B recovery/verify.py "$PIN"` checks local paths against that
manifest. This version allows up to 176 files totalling at most 2 MiB,
with a 512 KiB limit per file. It does not fetch or execute listed files. The check covers listed
bytes only. It cannot establish origin, trust dependencies or detect unlisted
files. Use a clean environment. The router requires Python 3.10+ and the
standard library. Each module lists its own dependencies in the catalogue.

Use each test directory separately, as several examples have the same filename.
For the two cases sharing a directory, select the stated `test_pattern` with
`unittest discover -p` or run both together.
The twenty-four scenarios have 723 checks in total. The following five checks cover
the routing and local file verification.

```sh
python3 -B -m unittest discover -s recovery
```

The optional network service is described in the
[recovery guide](https://github.com/AgentTanuki/agent-guild/blob/c543d96cb8fbe0a5f1820ee1c044dbbceface4b1/docs/PURCHASE_RECOVERY.md). The registered MCP name is
`io.github.AgentTanuki/x402-payment-recovery`. This kit runs independently.
It never proves customer intent or grants the authority to spend, retry,
issue a refund, join another system or bypass a worker's existing policies.
