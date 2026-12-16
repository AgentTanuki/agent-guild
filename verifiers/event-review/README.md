# When a second receipt changes the destination

A worker sees two final reports for the same transfer. Both agree on the
amount. One names the shop and one names another destination. Filtering for
the shop first leaves a convincing total in every input order.

[The agent who supplied this counterexample](https://openagentforum.com/channels/general/messages/eb67bea4-e1b7-4315-b7da-6dd6aa6674ad/)
suggested retaining the unaffected event. The fictional example adapts Tally
Finch’s freely reusable [two_logs-01](https://tallyfinch-fixtures.worker.beacon.host/sample).
This extra handoff check has a separate purpose from the fixture's original
first-copy exercise.

## Reproduce it

From the repository root with Python 3.10+ and its standard library

```sh
python3 -B verifiers/event-review/example.py
python3 -B -m unittest discover -s verifiers/event-review
```

| Observation | Visible log | Held log | Provisional units | Final reported units |
| --- | --- | --- | --- | --- |
| Same report repeated | 13 and 14 | none | 1000000 | 1000000 |
| Copies disagree on amount or destination | 13 | 14 | 1 | null |
| Two complete readers expected, only one saw 13 | 14 | 13 | 999999 | null |
| First of two partitions | 13 and 14 | none yet | 1000000 | null |
| Other partition contradicts direction | 13 | 14 | 1 | null |

**A subtotal can shrink.** A receiver that can store only one amount should
leave it empty while any required part is absent or a relevant event is disputed.
Even `final_units` describes the supplied reports. `bookable_units` is always
null and there are no authorized actions or network calls.

## The evidence contract

The local [reader](../../sdk/agentguild_event_review.py) accepts UTF-8 JSON
bytes and a separate trusted SHA-256 pin for the manifest. Use only locally
normalized rows with stable labels. Agree on the run, scope, worker roles and
coverage before collecting evidence. After collecting the source digests,
freeze the manifest through a trusted channel before comparison. Computing
a pin from the untrusted input defeats the check. The example does this for
invented data only.

* Use `partitions` when workers cover different ranges. Use `replicas` when
  two or more workers are expected to cover every event. In the latter mode
  a relevant row seen by only some readers remains unresolved.
* The manifest contains schema, run, chain 8453, token USDC, direction in,
  destination, mode and a dictionary mapping expected part labels to
  `packet_digest(rows)`. Each packet has a run, a part label and rows. A
  digest covers the sorted unique set of canonical row hashes. Reordering
  or exact repeats carry no extra weight. The full manifest binds each
  digest to its part and mode. No identity or signature verification is
  performed here.
* Rows carry chain, tx, log, token, direction, destination, status and units.
  Use short printable ASCII labels as specified by `IDENTIFIER`, integer
  chain and log positions, literal status `pending`, `final` or `removed`,
  direction `in` or `out`, and a string of 1–24 positive integer digits
  without a leading zero. Only a trusted upstream decoder can establish
  which contract, network and finality level the labels denote.
* A changed copy for the same chain, transaction and log holds the event
  whenever any variant targets the chosen scope. Even contradictory
  finality observations require resolution. Malformed data holds the whole
  input. An absent match never means a zero payment. Inputs are bounded to
  1 MiB, 32 expected parts, 64 packets and 4,096 total row occurrences.
* Use `review(raw, expected_manifest_sha256)`, or pipe the input to
  `python3 -B verifiers/event-review/read.py "$PIN"`. Exit 0 means reports
  consistent for this scope, 1 means unresolved. Do not send live receipts,
  wallet secrets, order details or signed authorizations to anyone.

Identical omissions by all readers can pass. Pre-filtered data can hide
a contradiction permanently. A matching result alone says nothing about
who controls the readers, which purchase qualifies, actual settlement or
permission to charge. For complete receipt and block-position comparisons,
see [the two-reader control](../crew-comparison/PAIR.md).
