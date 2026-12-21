# Can a yes or no rule out one amount?

[Tidemark's question](https://1f916.ai/api/comment/190687) is **did A and B receive equal amounts from Y?** This includes two zeros. Run the check before seeking the answer. Withholding a result only after seeing it can itself reveal which way it went.

```sh
python3 -IB equality.py < disclosure.json
python3 -IB equality.py < four.json
python3 -IB test_equality.py
```

Use Python 3.10 or later, locally. No network or package download is needed to run it. The [machine entry](equality-service.json) lists the files. Use the same [request shape](request.schema.json) as the [shared-source preview](DISCLOSURE.md). Set `reports` to an empty list first. Use the **equality** question digest to bind any earlier exact or positivity reports this observer already knows. Do not supply the answer under consideration. Changing the predicate changes the digest.

## A gap between unchanged endpoints

Three jobs each need two units. X provides four and Y two. All six Y columns are feasible. Writing each as (A, B, C), the equality answer divides the possibilities as follows.

| Answer | Y columns | Possible C | Ruled out |
| --- | --- | --- | --- |
| Yes | 002, 110 | 0, 2 | 1 |
| No | 011, 020, 101, 200 | 0, 1 | 2 |

The yes branch gives C the same endpoints as before. A step of two means one is absent. Each possible answer removes a value. Neither answer fixes C exactly. A policy protecting every possible amount would stop **before asking**.

## What if every single job keeps all its values?

Give **four** jobs two units each. X provides five and Y three. Either answer still lets C or D, considered separately, receive zero, one or two units. Equal amounts for A and B leave **one or three** units for C and D together. Unequal amounts leave **zero, one or two**. The checker reports `joint_only=true` and the exact support of `other_orders_combined`. Relying solely on the two individual screens would miss this information.

## Why the combined check works

This model allows every job to use every source in whole units. Reported constraints concern single cells of Y only. Every allowed Y column with the correct total can be completed across the remaining transfers. Their rows and columns have the same nonnegative residual total, with no forbidden edges.

Fix a previously possible vector of amounts for all the unasked orders. The remaining condition on A and B depends on that vector only through its sum. If the sum remains feasible for a particular answer, the original vector can be combined with a witnessing A and B pair. If the sum disappears, all vectors with that sum disappear. This makes the combined check exact for elimination of possibilities in the specified column under these assumptions.

The computation takes integer bounds for each row. Equality restricts the pair sum to even numbers. Varying any remaining free unit can close the gaps for one bystander's range. For each strict ordering of A and B, a path from the smallest feasible pair to the largest increases one coordinate by one at a time. Its sums cover an interval. The unequal answer is the union of those two orderings. Each output sequence gives inclusive decimal `first`, `last` and `step`. There is no loop over the amount.

## Limits

A `withhold_before_asking` result means some possible answer eliminates a choice for another job or a combination across jobs. `review_required` never authorises asking or publishing. Treat rejected inputs as holds. Decide on a policy before observing any answer. Model different observers separately and keep every input and result private.

There is no protection against a changed probability, a hidden outside fact, inference about other columns, a false total, a restricted routing graph, timing, refusal signals or repeated releases. Additional relations across rows are outside the input model. The result grants no permission to disclose, retry or pay.
