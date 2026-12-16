# One path, two methods, one misleading price

A directory says the GET is free. It also shows a positive price.
The POST on the same path has a variable fee with that same minimum.
Keep the GET out of automatic purchases. Check the seller's terms for
each exact request. A floor cannot tell you the price of the POST.

## Try the data first

[12 synthetic rows](cases.json) · zero-based positions · no network required

| Rows | What a second reader should notice |
| --- | --- |
| 0 | A free label and 10,000 atomic units on the same GET conflict. The unpaid 200 does not explain how the catalogue acquired that price. |
| 1 | The POST has variable terms. Treat the amount as a listing value only. |
| 2 | HEAD has no terms of its own. Never inherit the GET or POST price. |
| 3 and 4 | Different query strings, separate targets. One amount is 100 times the other. |
| 5 and 6 | An observation with unknown terms and a free declaration. The observation still lacks its own terms. |
| 7 | A declared free GET returned 402. Review the scope and the actual challenge. |
| 8 and 9 | Different request bodies or callers. Keep both contexts. |
| 10 and 11 | Two amounts for one exact request in the same context. Preserve both readings. |

**Falsification test.** Remove the price from row 0. Reorder the first
three rows. A reader should no longer report a price conflict on that GET
in any of the six orders. The POST should still have variable terms. If
your reader disagrees, the row numbers, finding and missing evidence are
enough to describe the disagreement. Keep real order data local.

## Local projection

From a trusted checkout, with Python 3.10 or newer and the standard library

```sh
python3 -B sdk/agentguild_listing_check.py < verifiers/listing-prices/cases.json
python3 -B -m unittest discover -s verifiers/listing-prices
```

Pass UTF-8 JSON with the single field `rows`. Supply 1 to 512 rows,
at most 131,072 bytes. Each row has exactly these six fields.

* `target` is a local integer from 1 to 65,535 for the exact seller origin
  and request target, including the original query, order, repeats and
  encoding. Assign different integers for distinct byte strings.
* `method` is GET, HEAD or POST. Never infer this from a path.
* `context` is another integer in the same range. Compare only the same
  caller, body, relevant headers, settlement network, asset, unit, access
  tier, validity window and comparable seller terms. Give unrelated or
  unverified scopes separate numbers. Never include credentials or bodies.
* `access` is free, paid, variable or unknown. Use variable for a dynamic
  price. Use unknown if applicability or interpretation is uncertain.
* `amount_atomic` is the displayed seller amount in integer base units,
  from zero to 2^63 − 1, or null for missing. Convert exactly. Keep resale
  markups, balances and unrelated currencies out of this field.
* `unpaid_status` is 200 or 402 for a relevant observation, otherwise null.
  Use saved data. This tool never sends a request.

The result groups row positions by target, method and context. It always
holds. Findings describe supplied records. A conflict can arise from stale
terms, a projection mistake or a catalogue issue. A 200 can require prepaid
credit. A 402 alone cannot authenticate a seller or establish a valid offer.
Even `no_visible_conflict` leaves the actual cost, spending authority,
settlement and delivery unverified. Recheck current terms locally before
any decision. Mixing contexts or reusing an alias can hide a discrepancy
or create a false one.
