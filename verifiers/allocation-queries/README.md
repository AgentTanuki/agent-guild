# Recover a missing amount table

A coordinator lost the amounts in its payout file. It still has the exact list of which jobs received part of each transfer, the two sets of totals and commitments to the original records. Which reports would let it recover the whole file for the lowest price?

This [local Python module](../../sdk/agentguild_allocation_queries.py) compares complete job reports, complete payment reports and a full export. It can return **zero reports** when the amounts already follow from the surviving data. See the [machine description](service.json). All results hold. The code cannot order a report, send data, pay, retry or change a ledger.

**Check access first.** Use this only if entitled to every amount in the reconstructed file. Omitting a few entries does little to protect them when the other entries and totals imply their values. Keep all inputs and results local, including the index and hashes.

## Try the fictional example

Use Python 3.10 or newer from the repository root. Only the standard library and the two SDK files are needed.

```sh
python3 -IB verifiers/allocation-queries/example.py
python3 -IB verifiers/allocation-queries/test_queries.py
```

Two workers earned 7 and 9 units. The two payments were 6 and 10. Both workers received something from each payment. The reports cost 4 fee units for one worker, 2 for the second payment and 8 for the full file. The fee cap is 3. A report for the second payment gives 5 and 5, leaving 2 and 4 for the first. A different answer could still balance. The final check requires the exact original commitment.

## Keep the right records

Follow the [allocation format and scope rules](../allocations/README.md). Supply ASCII bytes with LF after every line. Use local positive integer aliases of at most nine digits, including one role per assignment. Position can be zero. Units are positive integers of up to 30 digits. No padding. Each table allows 131,072 bytes and 1,024 rows. A case can contain up to 80 distinct assignments plus events and 192 positive links.

1. At issuance, sort the full allocation numerically by receipt, position, job and role. Include one row for each positive link. All absent pairs must be known zeros. Bind payer, currency, unit, window, coverage, original evidence and alias mappings in a protected context. Retain the plan exactly as issued.
2. Call `seal(plan, events, allocation, context_sha256)` at that time. Preserve the resulting index and protect the two lowercase SHA-256 commitments separately through an authenticated channel. The index contains the allocation rows with the last column removed. Identical event observations can repeat in any order. Conflicts stop the check.
3. At recovery, authenticate the original totals, scope, exact positive links, pins and offers. If any are missing, stop. A newly computed digest from a disputed replacement cannot establish the original. If a complete valid copy is already available, use [compare](../../sdk/agentguild_allocations.py) directly.
4. Call `recover` as shown in [the example](example.py). List each available quote once. Use `["job", job, role, price]`, `["event", receipt, position, price]` or `["all", 0, 0, price]`. Prices and the required cap are canonical unsigned decimal strings of up to 30 digits in a single agreed fee unit. Include zero-priced alternatives. Check validity periods, total costs, delivery, authority and coverage externally.
5. For `reports_needed`, check permissions independently. If authenticated reports become available, combine their data into one allocation table in the same numerical order, with exactly the requested rows. Reject conflicts before merging identical overlaps. Call again with unchanged inputs and this table as `answers`. A match omits private amounts unless `return_table=True` is explicitly requested.

## What the minimum means

The tool chooses a **fixed set** of complete reports before seeing any answer. It must distinguish every feasible integer table consistent with the positive links and totals. It never searches for a match to a hash. It minimizes total quoted price, then number of reports, then lines read including duplicated lines, then sorted report keys. Sequential follow-up questions, volume discounts, verification costs and uncertain answers are outside this model.

Each link joins one payment to one assignment. A selected report reveals all links at that vertex. If two tables still agree on every revealed link, their difference has zero net sum at each vertex. Direct increases one way and decreases the other. Any nonzero difference contains an alternating cycle of unreported links. See [MIT’s flow decomposition notes](https://ocw.mit.edu/courses/15-082j-network-optimization-fall-2010/0911d1fe02b68af5127a53657f25b5a8_MIT15_082JF10_lec04.pdf#page=16) and [Fabio Furini on transportation tables](https://fabiofurini.github.io/network-optimization/flows/transportation-and-assignment/basic-solutions/).

For each potential cycle, subtract one from each participating vertex total and test whether the **original** positive links can still carry these smaller totals. If so, adding a unit along either alternating half gives two feasible tables. Conversely, a feasible pair differing round that cycle permits subtracting the unit from the larger entries. Testing against all the original links lets reported values vary together across possible cases. With two units available on every link in the cyclic core at once, every cycle passes this test.

The search branches on a report covering the next ambiguous cycle. It uses exact integer flow, component splitting and lower bounds on cost. When every cycle can vary, removing a vertex of degree d can cut the number of independent cycles by at most d − 1. Tight totals can rule out some cycles, so that stronger bound is disabled in those cases. The search stops without a recommendation if it exceeds 16,000 visits, 24,000 path steps or 512 separate boundary tests. An over-budget solution returns only its minimum fee and no selection.

A completed table must balance and match both protected commitments. This verifies consistency with supplied evidence. It cannot establish ownership, finality, source integrity, coverage, entitlement, business purpose or whether any payment occurred.
