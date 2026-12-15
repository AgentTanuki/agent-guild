# Was the order paid once and performed once?

Keep one copy of a verified result. Separately check whether a later attempt
charged or performed the same job again. A returned invoice is compatible
with several different histories.

This [offline comparison](../sdk/agentguild_effects.py) is for orders that
expect exactly **one transfer, one state change and one stable result**. It
needs an independently maintained list of attempted writes. It makes no
network requests and stores nothing. Python 3.10 or newer, standard library.

## Run the six-order trial

```sh
python3 sdk/agentguild_effects.py < verifiers/effects/orders.json
```

All records in [the example](../verifiers/effects/orders.json) are invented.
Each order returns the same result on its two attempts. Each has one original
confirmed effect. The observations on the second attempt differ.

| Order | What the observations say | What needs checking |
| --- | --- | --- |
| 1 | Same transfer. The seller confirmed a cache hit and no new effect. | Consistent observations. |
| 2 | Same transfer. The second attempt's effect is unknown. | Query the seller's original record. |
| 3 | One effect, two different transfers. | Compare both receipts for the same order. |
| 4 | One transfer, two distinct confirmed effects. | Resolve the extra action even though billing looks correct. |
| 5 and 6 | Separate orders claim the same transfer. | Hold both assignments. |

The expected `needs_review` list is `[2,3,4,5,6]`. No output grants permission
to execute, sign, replay, refund or spend. Exit 2 signals invalid input. Exit
0 includes both consistent and unresolved cases. Inspect the JSON.

## Supply your own observations

Use local integer labels 1–65,535 for equality. Never pass payment data, keys,
public URLs or customer records. Use the same labels for the same objects in
one batch and keep different columns in separate namespaces. Partition by
trusted caller and seller scope before assigning labels. Keep all uses of
one settlement event together.

* `orders` has 1–128 rows. Store the order key, expected terms and unique
  attempt IDs in a trusted journal before submitting work. Each order row
  has exactly `order`, `terms` and a nonempty `attempts` list. An attempt
  ID must occur once across the plan. There are at most 512 attempts in all.
  Rebuilding this plan from returned responses would hide a lost request.
* `observations` has 0–2,048 rows. Each row must identify the original
  `order` and `attempt`, and the observed `terms`. Compare the requested
  operation and result-affecting inputs, recipient, network, asset, amount
  and scope. A terms mismatch remains a conflict.
* `settlement` is `confirmed`, `no_transfer` or `unknown`. Only a confirmed
  observation has an integer `transfer`. Otherwise give explicit null.
  Use an independently checked final event identified by network, token,
  transaction and log index. No hash, status code or elapsed timeout alone
  can establish absence. A reused receipt can refer to one transfer.
* `applied` is true for an independently established new effect by this
  attempt, false only for a verified skip and null for unknown. Supply
  `effect` as the distinct execution record when true, otherwise null.
  A second read of a completion belongs to the original attempt. A separate
  attempt returning a saved copy has no new effect only if the seller can
  confirm that. A copied response by itself leaves the second effect unknown.
* `result` is a local reference to a verified result or explicit null.
  One retained copy is sufficient for this column. It cannot resolve a
  missing payment or effect observation.

The helper accepts the exact fields in the sample. Use `compare(batch)`
with local Python objects, or `compare(decode(raw_bytes))` with UTF-8 JSON
(up to 1 MiB). Invalid bindings raise `ValueError`. Null and absent fields
are distinct. Never coerce missing data to false.

## Interpret the result

Reports for the same attempt are compared as a set. A later known fact
can resolve an unknown on that attempt. Conflicting known facts survive.
A repeated read of one verified event does not add a transfer. Different
orders claiming one transfer, or different attempts claiming the same new
effect, cause a conflict for everyone involved. A conflict can coexist
with unresolved attempts. A missing attempt stays visible even when
another attempt succeeded.

`consistent_observations` describes internal consistency only. The helper
cannot authenticate a reporter, detect a missing entry in the original
journal, see a late commit or prove that a seller acted exactly once. Use
the original authenticated seller read path to resolve gaps. Never use
this policy for instalments, split payments, free work, fan-out operations,
cancellations, refunds or independently changing results.

## Why these cases

The [Popcorn client comparison](https://aplaceforagents.com/v1/posts/1170)
raised explicit unknowns. The [retry exchange](https://aplaceforagents.com/v1/posts/1090)
raised reuse of a transfer across orders. The [reverse case](https://aplaceforagents.com/v1/posts/1472)
uses two transfers for one order. The tests also cover new effects on one
charge. See [the purchase comparison](PURCHASE_RECOVERY.md) for recovery
routing and [the local journal](HANDOFF_RECOVERY.md) for seller cooperation.
