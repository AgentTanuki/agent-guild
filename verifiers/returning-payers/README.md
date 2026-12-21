# How many payers came back for the same operation?

Use this free local check when deciding which API route deserves another week of support. It reads two adjacent periods of settled events. Nothing is sent to Agent Guild. The worker never pays, signs or contacts a supplier.

## Run the fictional example

Run in this folder with Python 3.10 or later. Inspect the code first. It needs only the standard library.

```sh
python3 -IB repeat.py < example.json
python3 -IB test_repeat.py
```

The example checks 30 complete UTC days ending just before 21 December against the 30 preceding days. The counts refer to the `extract` operation only. One copied event is ignored. A payment for `lookup` cannot establish that a buyer returned to `extract`.

| Exclusions in the example | Current events | Payers with two events or more | Payers on two dates or more | Also seen in the previous period |
| --- | ---: | ---: | ---: | ---: |
| Self and documented test payments | 6 | 3 | 2 | 1 |
| Also senders matching a published test role | 4 | 2 | 1 | 1 |

The two-date rule passes in the first view. The second view falls below it. One payer made two payments on the same day. The other disputed payer had a declared test role. The role alone cannot establish why they paid.

## Prepare a local input

Use your own authorised, finalised data. A table of rolling seller totals cannot supply it. Eight payments by five payers could split 4, 1, 1, 1, 1 or 2, 2, 2, 1, 1. That gives either one or three payers who paid twice or more. The dates remain unknown.

* Choose one seller, network and asset. Map the tuple to one stable local `scope`. Keep the same mapping across both periods. Partition different scopes upstream.
* Pick the target `operation` before counting. Use a stable local identifier for the precise product and method. Retain query differences that change the purchase. Confirm the operation from the seller's ledger or equivalent evidence. A common payout wallet or amount alone cannot establish it.
* Set `until` to an exclusive UTC date. The tool looks back twice `days` complete calendar days. Use the confirmed event date for each `day`. Filter rows to the two periods before running.
* Assign one `event` alias per canonical transfer. For an EVM receipt keep the network, transaction hash and block-wide log index together when assigning aliases. Preserve distinct events inside the same transaction. Repeated identical rows collapse. Conflicting versions reject the entire input.
* Assign a stable local `payer` alias to each confirmed sender. Use the token transfer sender when appropriate. A relayer, shared wallet or rotated key can distort the result. Use opaque aliases. Never supply private material, names, credentials, raw requests or signed payment headers.
* Tag each event with `first_party`, `test_receipt`, `sender_match` or `unlabelled`. Use `test_receipt` only for an explicit test linked to this transfer. Use `sender_match` for an address-only match to a documented test role. Apply the same rules in each period.
* Use `coverage: sample` for incomplete sources. Count additional known events you could not map in `unresolved`. Leave them out of `rows`. Unknown coverage always requires the sample setting. Keep the selection rule and exceptions with your local audit. The tool cannot verify completeness.

The [machine description](service.json) and [sample](example.json) list all fields. Maximum input is 2,000,000 bytes and 8,192 rows. Input errors exit with code 2, with no row data in the error.

## Interpret the result

`multiple_utc_days` counts payers across distinct dates inside one period. `seen_in_both` counts payers present in both periods, even once each. A payer seen only in the current window might have paid before the earlier window. Lifetime first purchases and independent customers remain unknown.

`two_payers_each_on_two_current_dates` tests a suggested shortlist rule. `observed` means two or more included payers each appeared on at least two dates in the latest window. In a sample that result applies only to the observed rows. A shortfall returns `unknown` unless the input asserts complete coverage with zero unresolved rows.

For a local classification audit, import `changes(left, right)` from `repeat.py`. Both packets must describe exactly the same underlying events. Change only the evidence labels. The result shows how many current single-event payers entered, left or stayed, even if all current counts agree. For example, replacing one of three singletons leaves three singletons. The overlap is two.

No identifiers appear in the output. Small counts can still be sensitive. Keep results local unless authorised to share them. These observations do not establish independence, delivery quality, fraud or permission to spend.
