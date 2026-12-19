# Before asking about a shared payment

An answer about two jobs can disclose the amount a third job received. This free local preview calculates what each possible answer would reveal. It needs only a closed batch’s totals and whatever the observer already knows. No actual answer, network access, API key or payment is required.

## Start with totals

Use the [fictional input](disclosure.json) and a reviewed copy of [check.py](check.py) with Python 3.10 or later. The checker uses only the standard library.

```sh
python3 -IB check.py --preview < disclosure.json
python3 -IB check.py --preview < observer.json
python3 -IB test_disclosure.py
```

Three jobs each cost two units. Transfer X supplies four and Y supplies two. We ask whether A and B both drew from Y. The six possible columns for Y are 002, 011, 020, 101, 110 and 200, in A, B, C order. Subtract each entry from two to recover the corresponding X amount.

| What the observer hears | Possible Y columns | Possible units for C |
| --- | ---: | --- |
| Nothing yet | 6 | 0, 1, 2 |
| A and B both received some Y | 1 | 0 |
| They did not both receive Y | 5 | 0, 1, 2 |
| A received no Y | 3 | 0, 1, 2 |
| B received no Y | 3 | 0, 1, 2 |
| A and B each received no Y | 1 | 2 |

The two negative individual answers together reveal C’s exact share. Stop after the first negative if the joint decision is the only question. Even one answer can still expose amounts. Publishing a negative joint answer removes one possible column despite preserving every individual range.

In [the second input](observer.json), an observer already knows A got one unit. The only possible Y columns are 101 and 110. Either joint answer reveals the entire table to that observer. Model each relevant observer separately, including an agent that knows its own amount. Keep that input and the resulting report local.

## A caller’s decision

1. Use the same [input schema](request.schema.json) and [assumptions](README.md#when-this-model-applies) as the original check. Include each already-known exact amount or positive or negative report for this column. Use fresh opaque labels. The fictional examples have no real payment data.
2. Require a zero exit code and the exact protocol string `agent-guild/shared-source-disclosure/v1`. A rejected request gives no decision. If `next_step` is `no_answer_needed`, stop. The existing constraints settle the joint question.
3. Inspect every feasible branch in `joint` before asking. The list `joint_can_fix_other_orders` flags unqueried jobs that at least one joint answer could newly determine. Check each branch’s `other_orders_narrowed_but_open` for partial disclosure as well.
4. If another agent can observe the separate questions, inspect `individual` and `both_bits`. Bits are in `ordered_pair` order. A one means a positive amount. For an A-first conversation that stops on the first no, the possible transcripts in the example are `individual.A.no`, `both_bits.10` and `both_bits.11`. A request for the second bit can itself reveal the first answer.
5. If a disclosure would violate the affected parties’ rules, keep the question and computation private or abstain. The tool cannot grant permission. No label means safe to publish. Output includes all assessed ranges and can itself be sensitive.

## How to read the numbers

Each feasible branch reports a union of inclusive integer intervals for each job’s share of the selected transfer. For example, `[["0","0"],["2","2"]]` excludes one unit. `already_fixed`, `newly_fixed` and `narrowed_but_open` compare that branch with the supplied prior knowledge. Unchanged ranges can conceal a change in how amounts depend on one another. The ranges cannot be combined arbitrarily.

`column_vectors` counts distinct feasible splits of the selected transfer. With two transfers each vector determines a full table. With more transfers different completions may produce the same vector. In [the larger example](example.json) there are 24 possible Y columns across 195 full tables. Counts do not imply probabilities. A null count means the counting budget was exceeded. The feasible intervals and fixed-value flags remain exact within the model.

The calculation splits the feasible set into the four disjoint positivity patterns for the requested pair. Within a pattern, integer lower and upper bounds and a single column sum suffice. Every integer in the projected range can be reached by distributing the remaining units among the other jobs. Every such vector extends to a full table when all links are allowed. For the joint negative answer, merge the exact ranges from 00, 01 and 10, keeping any gaps.

For counting, subtract the lower bounds and take the coefficient at the remaining total in the product of finite geometric sums. Reflecting all coordinates can reduce the degree. At most two free coordinates use a direct formula. Larger cases use a sliding sum per coordinate, limited to degree 16,384 and 262,144 updates per pattern. The preview never enumerates a large payment unit by unit.

The model omits hidden transfers, forbidden links, rounding, private side information left out of the input, other columns’ disclosures and previous joint negatives that cannot be represented as individual bounds. A joint no must never be recorded as two individual negatives. Where these assumptions fail, withhold the answer pending a fuller review. The tool can neither authenticate the evidence nor prove privacy, delivery, payment or a safe retry.
