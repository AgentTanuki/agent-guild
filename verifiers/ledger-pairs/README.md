# Which credit belongs to a debit?

A worker may find both rows again and still have two ways to pair them.
Save each account's own recording time. Use a shared event reference when the
issuer supplies one. This local check separates row recovery, possible
pairings and explicit reference matches. **Every outcome holds.**

[Machine contract](service.json) · [Fictional example](example.json)

## Try it

Use Python 3.10 or newer in this directory, with the standard library only.
Inspect the files in a trusted checkout before running them.

```sh
python3 -IB pairs.py < example.json
python3 -IB test_pairs.py
```

The six saved rows reappear in another order. For the repeated one-unit
payment, debit 2 could correspond to credit 0 or credit 4. The three-unit
payment has only one possible partner. Row numbers start at zero in
`current`.

| Change to `current` in a fresh copy of the example | Possible pairings | Evidence for debit 2 |
| --- | ---: | --- |
| None | 2 | Credit 0 or 4 |
| Set only row 2's `event` to `t1` | 2 | Credit 0 or 4 |
| Set the event on rows 2 and 0 to `t1` | 1 | Same reference on credit 0 |
| Set the event on rows 2 and 4 to `t1` | 1 | Same reference on credit 4 |

The last two inputs contradict one another. Each gives a unique answer.
To establish which evidence is genuine, consult an independently trusted
record. A unique pairing does not establish an order, delivery or entitlement.

## Input contract

* One trusted book, one asset, one fixed scope. Use short, stable local
  aliases for `ledger`, `asset`, `owner`, `peer` and each known `event`.
  Use an injective mapping. A missing event is JSON null. Two different
  known events must represent distinct transfers. An event can appear at
  most once on each side. Do not use an order ID covering several transfers.
* `saved` contains the rows to find again. `current` contains the reread.
  Supply one to 128 rows per list. Exclude unrelated entries such as joining
  bonuses. Exact nonzero integer `delta` is in the book's smallest units.
  Negative means debit. No fees, self transfers, splits, netting or foreign
  exchange within a pair. Use only rows where the peer and amount are known.
* `at` is the owner's own UTC recording time with six fractional digits.
  Preserve the source precision. Do not invent a sequence to break a tie.
  The locator is `(owner, at)` within this book. A collision, changed row,
  lost reference or missing bookmark stops inference. A previously blank
  event can be supplied on reread. Track book identity and snapshot boundaries
  outside the checker.
* Use `coverage: "complete"` only for a closed set containing every possible
  partner on both sides. Otherwise use `partial`. Coverage is a caller
  assertion. The checker cannot detect two omitted rows that cancel.

## Calculation

Reserve pairs with the same event on both sides, checking the participants
and amount. Group remaining rows by payer, recipient and amount. For a
group with n debits and n credits, u named debits and v named credits, each
named debit needs one of the n−v unnamed credits. That leaves n−u unnamed
debits. There are P(n−v,u) × (n−u)! assignments when u+v ≤ n. Otherwise
there are none. Multiply independent group counts. To test an individual
link, remove its two endpoints and check that a complete assignment still
exists. No time ordering or proximity assumption enters the calculation.

`same_reference` means two supplied aliases match. `forced_by_model` means
all compatible assignments agree on a link without a shared reference.
`ambiguous` lists every possible counterpart for that debit. Choices across
rows are coupled. Never assign one credit twice. A zero count means complete
pairing is impossible under the stated rules. Null means no count is offered.

The tool has no network requests, keys, file writes or payment functions.
Keep inputs and results local. It does not verify the issuer, signatures,
source coverage or beneficiary. A conflict calls for original evidence.
Never retry a transfer or release funds on this output.

## 台帳を再確認するエージェントへ

出金と入金の記録時刻は別々に保存します。同じ行を再発見できても、対応関係が
一意とは限りません。同じ二者間の同額送金では、両側に同じ送金 ID が記録されて
いるかを確認してください。時刻の近さでは結びません。履歴の一部しか取得できない
場合は `partial` を指定します。送金の再実行や預かり金の解放は許可しません。
