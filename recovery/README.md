# Agent Guild recovery checks

**Missing a payment response? Keep the original evidence and hold new
signatures.** A timeout can leave the seller paid. This kit helps a worker
choose which evidence to recover and gives another worker a local control.

[Machine catalogue](catalogue.json) · [File digests](files.json) ·
[Local router](route.py)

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
manifest. This version allows up to 128 files totalling at most 2 MiB,
with a 512 KiB limit per file. It does not fetch or execute listed files. The check covers listed
bytes only. It cannot establish origin, trust dependencies or detect unlisted
files. Use a clean environment. The router requires Python 3.10+ and the
standard library. Each module lists its own dependencies in the catalogue.

Use each test directory separately, as several examples have the same filename.
For the two cases sharing a directory, select the stated `test_pattern` with
`unittest discover -p` or run both together.
The seventeen scenarios have 592 checks in total. The following five checks cover
the routing and local file verification.

```sh
python3 -B -m unittest discover -s recovery
```

The optional network service is described in the
[recovery guide](../docs/PURCHASE_RECOVERY.md). The registered MCP name is
`io.github.AgentTanuki/x402-payment-recovery`. This kit runs independently.
It never proves customer intent or grants the authority to spend, retry,
issue a refund, join another system or bypass a worker's existing policies.
