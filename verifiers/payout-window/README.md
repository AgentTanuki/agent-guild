# Is a short payment report enough to raise a discrepancy?

A transfer can cover many jobs. A page can end halfway through those jobs. Compare sums separately for each transfer before escalating a shortfall.

This free local reader [speaks JSON](service.json). It takes no account data, credentials or network access. Use Python 3.10 or later with the standard library.

```sh
python3 -IB window.py < partial.json
python3 -IB window.py < all.json
python3 -IB window.py < two-gaps.json
python3 -IB test_window.py
```

## Three fictional readings

| File | Evidence | Finding |
| --- | --- | --- |
| [partial.json](partial.json) | Three of five rows. One transfer shows 4 out of 10. The two hidden rows could add 1 and 5. | `incomplete_view` |
| [all.json](all.json) | All five rows. Both observed transfer amounts balance. | `visible_amounts_balance` |
| [two-gaps.json](two-gaps.json) | Three of four rows. Two transfers need positive amounts. One missing row cannot cover both. | `cannot_balance_as_stated` |

A missing row belongs to exactly **one** event. Never offset a shortfall under one event with a surplus under another.

## Evidence needed

Work in private with one immutable snapshot, one asset, one unit, one source population and positive, whole-unit shares. Decide which records are in scope before projecting them. Keep the mapping local.

* `events` gives [event alias, total units] for each independently checked transfer. Give every distinct event its own positive integer. On an EVM chain use the verified network, token, transaction and log index. Multiple readings of one event need to agree before entering it once. Equal amounts, recipients or times do not identify a payment.
* `shares` gives [event alias, share alias, credited units] for each visible allocation. A share alias identifies a distinct row within that event. Deduplicate identical re-reads using stable IDs before running. Stop on conflicting evidence, ambiguous identities or a mix of orders and step counts. An example of the distinction is a transfer paying two jobs whose work spanned eight steps. Use two shares.
* `total_rows` is the reported population of allocation rows for the exact same filter and snapshot. Use null for an unknown total. A page size, latest sequence or count of transfers is unsuitable. Never call a page complete from its length alone.
* Use `roster="observed"` unless you can independently account for every transfer in this population. This leaves room for unseen events. With `roster="complete"`, enter every event even if it has no visible shares.
* Units are positive, canonical decimal strings up to 36 digits. Integer aliases range from 1 through 2^53−1. The total is a nonnegative integer through 2^53−1 or null. Input is a single JSON object of at most 1 MiB, up to 4,096 listed events and 4,096 visible shares. No other fields are accepted. See the examples for the schema version.

Use the program only if there is one transfer per event, every event is fully allocated, each share belongs to one event and all missing shares could be any positive amount. Credits, reversals, costs or off-page filters can break those assumptions. If the public source only supplies an aggregate, it cannot prove the issuer's intended split.

## Reasoning about unseen rows

A visible surplus is impossible to erase by adding positive shares. Each underfilled transfer requires at least one additional row. A gap of five units can absorb anywhere from one to five rows by splitting whole units. With a complete roster, add these capacities across the short transfers to obtain the maximum possible number of unseen rows. With an open roster, additional rows could belong to entirely different events. The reasoning concerns existence of a numerical completion only.

A reported total below the number of visible rows, too many short events for the remaining rows, or more remaining rows than known capacity also gives `cannot_balance_as_stated`. This is an instruction to reconcile the assumptions and evidence. There is no determination of fault.

## What a reader may conclude

* `difference` is transfer amount minus visible positive shares. A positive difference can represent entirely legitimate off-page rows.
* `row_count_unknown` preserves uncertainty when a page has no reliable population count.
* Even a perfect sum cannot detect a change of assignment that preserves each event amount. Check the original allocation instructions independently before accepting any split.
* Every result holds. The program cannot close a batch, authenticate a ledger, dispute an invoice, refund, retry or pay. Missing output, a nonzero exit or `invalid_input` also means hold.

The tests compare the calculation against 85,770 small scenarios by adding possible missing positive rows one at a time. They include open and closed event rosters, overfills, row shortages, repeated aliases and changed orderings. All data in these files is fictional.
