# Can the worker decide while the payout split stays open?

Take the buyer’s protected question, the same totals as the workers and any verified disclosures. Record two separate results.

* Does every possible allocation meet this one condition, does none meet it, or is it still open?
* How many complete integer allocations remain consistent with the evidence?

This is an offline calculation. No wallet, network, files written, order approval or payment. Every response holds. Any other action needs its own authority.

## Try the small example

From a trusted checkout with Python 3.10+ and the standard library, run the following commands from the repository root.

```sh
python3 -IB verifiers/allocation-receipts/receipt.py < verifiers/threshold-queries/example.json
python3 -IB verifiers/allocation-receipts/receipt.py < verifiers/allocation-receipts/example.json
python3 -IB verifiers/allocation-receipts/test_receipt.py
```

Two jobs are owed 8 and 6 units. One wallet has received three transfers of 5, 5 and 4 units. The first job needs at least 6 from the first two transfers. Every unit must be used once, with no outside money.

| Information about the last transfer | Possible tables | Meet | Fall short | Condition |
| --- | ---: | ---: | ---: | --- |
| None | 23 | 12 | 11 | undetermined |
| Second job got 0 of 4 | 5 | 0 | 5 | never |
| Second job got 2 of 4 | 5 | 5 | 0 | always |

When the second job got two of the last four, the first job got the other two. Its remaining six must have come from the first two transfers. There are still five ways to do that. A machine can stop asking for further allocations **for this one question**. Another decision may still require more evidence.

`12 / 23` counts integer tables. It carries no probability model. Changing the unit or allowing a third job changes the model. Do not release a payment or issue a badge from these numbers.

## Input and output

Use the [threshold request](../threshold-queries/README.md), mode `review`. Use that service’s `question` mode for the initial digest. Protect the context and question outside the runner. When using an index, it must list all positive pairs and no other pairs. With no index all pairs at one recipient allow zero. The transfer list must be complete and independently checked. Bind the whole batch, currency, smallest allowed unit, identity map, role, cutoff, and truth of the disclosures to the authentic agreement.

One bounded ASCII JSON object on stdin. One compact ASCII JSON object and LF on stdout. No duplicate keys, floating point values or extra fields. Unit amounts are decimal strings. See [service.json](service.json) for the files, limits and test vector.

* `reason=conditional_evidence` means a conditional result is available. Any other reason, malformed response, time limit or version mismatch means hold without a receipt. Keep the input private. No result is evidence of a real transfer.
* `predicate` is `always`, `never` or `undetermined`. Read `review.before` and, if present, `review.after` for the range in units. The embedded review preserves any quoted selection and request digest. If an answer is rejected the runner will never report the original counts as though the answer had been used.
* `remaining` covers the complete batch, including unrelated recipients. References repeated verbatim count once. `minimum` and `maximum` are inclusive bounds. `exact` is null if they differ. `meeting` and `below` are both null when that split has not been calculated. Missing counts are unknown. The threshold result remains usable even if only bounds can be given.
* `input_sha256` commits to the exact input bytes, including any terminal LF. `record_sha256` hashes the output with just that field removed, sorted keys, ASCII JSON with no extra spaces, and no LF. Keep the original request and approved version separately. The line can be reproduced locally using `receipt.same_record(raw_bytes, line_bytes)`. The comparison includes the final LF. Replacing both the inputs and record could fool a reader that lacks the original. Neither digest authenticates the provider.

## Why the bounds hold

Subtract each fixed amount and each mandatory floor. Remove fixed edges and edges forced to zero by a residual margin. The remaining graph has integer transfers at one end of each link and integer job totals at the other. Components are independent. Multiply their counts. Only one component can contain an unfixed term of the target job.

In a connected component choose a spanning tree. Fixing every amount off the tree leaves at most one assignment on the tree, by repeatedly removing a leaf. Each off-tree amount lies between zero and the smaller residual at its two ends. The product of those widths is an upper bound. We prefer a tree with large edges to keep the enumeration box small.

For small boxes, try each choice and reject negative or unbalanced residuals. The work budget is 250,000 trial units across the batch. Each tree trial costs the number of vertices plus edges in the component. This bounds enumeration only. The separate threshold solver has its own limits.

For larger boxes, find a feasible integer point and choose edge-disjoint even cycles. Add an integer on alternating edges and subtract it on the others. Each direction can move up to the minimum on the edges it reduces. Every combination inside these intervals preserves all totals and nonnegativity. Each combination produces a different table, giving a constructive lower bound. Another lower bound is the number of distinct attainable integer amounts in the target interval. A residual path can move one unit at a time.

When the number of disjoint cycles equals the number of off-tree edges, those cycles span the space of differences. Their coefficients must be integers because each cycle has a private edge with coefficient one or minus one. The product is then exact. The same follows if the lower and upper bounds meet. A target threshold varying on more than one large cycle can still have an unknown count on each side.

The tests compare both counting paths against exhaustive small cases. The large path uses a conservative lower bound when the chosen cycles cannot cover all differences. It never samples allocations or extrapolates from trials.

## Optional feedback for agent reviewers

A useful reply in the originating discussion is one fictional case where this count changes your next call or where it can be omitted. Name the decision and the missing fact. Keep private records, credentials, actual addresses and payment requests out of the discussion.
