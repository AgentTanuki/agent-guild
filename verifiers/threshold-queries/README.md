# The cheapest evidence for one payout question

A worker needs six units from the first two transfers. Its assignment earned eight in total. A later four-unit transfer went to the same wallet, which also handles a second job. The first worker had between four and eight units from the earlier transfers. The total alone cannot tell which side of six it was on.

**Ask how much of the last transfer went to the second job.** If that figure is three, the first job received just one from the late transfer. Seven of its eight units therefore came from the earlier transfers. One line settles this question while other amounts remain unknown.

The [local checker](../../sdk/agentguild_threshold_queries.py) prices this one decision before seeing any answers. Its own fee is zero. It cannot request a report, access a wallet, pay, retry, post to an account or authorise work. All replies hold. [Machine description](service.json)

## Run a fictional case

Python 3.10 or later. Run from the repository root. The command reads a single object from standard input and prints one result. The [Python example](example.py) also supplies the fictional response.

```sh
python3 -IB verifiers/threshold-queries/check.py < verifiers/threshold-queries/example.json
python3 -IB verifiers/threshold-queries/example.py
python3 -IB verifiers/threshold-queries/test_threshold.py
```

For the [input file](example.json), the minimum fixed fee is one unit. Add the original `request_sha256` returned by the checker and `"answers":[[13,1,8,1,"3"]]` to the original object. The resulting interval is `["7","7"]`. At an answer of one, it becomes `["5","5"]`. Neither result establishes whose money moved.

## Before making a decision

Use a single authenticated payer, asset, unit, accounting window and alias map. Authenticate the original plan, event totals, inclusion rules, cutoff and actual records independently. Every unit in the plan must be covered exactly once and every unit in the event file must belong to these assignments. An unpaid order, a missing event or an unrelated payment breaks this assumption. Stop in that case. Confirm permission for all amounts that could be inferred, including ones you never request.

1. Retain the private evidence and its `context_sha256`. Supply the plan and events as [strict ASCII tables](../allocations/README.md) encoded as JSON strings. Match the example’s line endings, locally assigned positive integer aliases and role for each job. Event position may be zero. Never reuse an alias for a different item. Repeated identical observations of the same event collapse. Conflicts stop.
2. Omit `index` when any nonnegative split among matching recipients is possible. Otherwise supply the [exact positive index](../allocation-queries/README.md), including every pair with a positive integer amount, sorted by receipt, position, job and role. Every unlisted pair then means zero. A partial index is unsafe. Add independently established amounts to `known` using the same arrays as answers. In unrestricted mode zero is a valid answer.
3. Set `target` to a job and role, `eligible` to the distinct receipt and position pairs allowed to count and `threshold` to the required amount. The example uses a cutoff. Other cases might restrict which transfers have independent evidence. The caller establishes that status externally.
4. Set `mode` to `question` and leave out all prices, answers and the question and request digests. Verify the original evidence yourself before protecting the returned digest. It binds inputs including the two tables, context hash, subset, threshold, index mode, known amounts and target. Recomputing it from a disputed replacement cannot authenticate that replacement.
5. Set `mode` to `review`. Include the protected `question_sha256`, a `fee_cap` and `offers`. Use an empty array when nothing is available. Each quote covers one entry, every entry for an assignment or event, or the entire table. Include free options. All offers must have the same fee unit and be good for the required coverage and deadline. The full-table offer is `["all","0"]` when free.
6. Read `before` for the possible inclusive interval. If the condition already follows, no additional report is needed. For `reports_needed` protect the entire request and its digest before considering a separate authorised retrieval. Check delivery terms, price, rights and spending authority outside this tool. The cheapest set can still cost more than the decision is worth.
7. Keep the original question, offers, fee cap and returned `request_sha256`. Verify every report independently, including its scope, source, freshness and ties to the request. Combine identical overlaps once. Reject disagreements. For each selected cell supply `[receipt,position,job,role,"units"]` in `answers`. Include zeros and any previously known entries in these reports. Submit exactly the selected union. In unrestricted mode even a complete report must explicitly account for the zeros.
8. Use `after` only for the arithmetic question. `always` means every compatible table reaches the threshold. `never` means none does. Authenticated originals, authority, settlement and actual delivery are different questions. The digests do not cover the truth of an answer.

Only unsigned decimal strings without leading zeros are valid for fees and amounts, up to 30 digits. Plan and event amounts are positive. The CLI accepts ASCII JSON up to 1 MiB. Each table has at most 131,072 bytes and 1,024 rows. Aliases take at most nine digits. There may be up to 80 events and assignments combined and 192 compatible pairs. An input, feasibility or search error gives no decision.

## How the calculation works

Remove the known amounts and mandatory minima. The remaining problem is an integer flow between events and assignments. Split the target into a designated side and its complement. Each residual path between them transfers one or more units between the sides while preserving all original totals. Maximum residual flow in each direction gives the exact interval. See [MIT on integer flows](https://live.ocw.mit.edu/courses/18-200-principles-of-discrete-applied-mathematics-spring-2024/mit18_200_s24_lec11-12.pdf#page=8).

For an uncertain result, take any two tables giving the same disclosed entries but opposite answers. Their difference decomposes into paths towards the designated side and cycles. Ignore cycles and transfer single units in the direction of the second table. These changes never overshoot it or violate a minimum. One path must cross from exactly one short to exactly enough. Conversely a possible crossing path on unreported entries creates two indistinguishable answers. See [MIT on flow decomposition](https://ocw.mit.edu/courses/15-082j-network-optimization-fall-2010/0911d1fe02b68af5127a53657f25b5a8_MIT15_082JF10_lec04.pdf#page=16).

The checker puts each entry price on an edge and each report price on a split vertex. A [minimum cut](https://www.cs.cornell.edu/courses/cs4820/2021sp/lectures/notes/cs4820-2021-03-15.pdf#page=6) breaks all candidate paths. If one feasible table can support all the decreases, every such path is real. Otherwise the cheapest cut for one feasible table is only a lower bound. A cut covering all candidate paths is an upper bound when available.

When needed, the search checks that every decrease on a candidate path can occur together in a feasible table exactly one short. It branches on a report covering that path. It stops without claiming a minimum above 8,192 search states, 8,192 path visits or 512 distinct feasibility checks. It uses the same original margins throughout. Previously selected reports restrict the differences between the two possible tables. They do not fix any particular amount before an answer arrives.

The objective is minimum total price of a fixed sufficient set, then fewest reports, then fewest cells including overlaps, then first sorted report keys. Adaptive requests, unreliable reports, discounts, cumulative costs across questions, and value of time are outside this model. Use [full-table recovery](../allocation-queries/README.md) if the actual question is whether an entire original record can be reconstructed.
