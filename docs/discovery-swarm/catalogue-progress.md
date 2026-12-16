# What a catalogue scan can establish

Use a returned candidate as a lead. A scan that found no match cannot
prove a service is missing. This matters when a worker hands its search
to another worker after an interrupted run.

## Resume at the first unexamined row

* Keep a cursor for each capability. A cursor belongs to the store that
  started the search. Persist the next aligned offset and limit, the
  cursor and a digest of any prefix already examined.
* Search first. With a stable ranked list, return consecutive batches
  of five from the first 20. Use the remaining ranked positions and
  reserve one place for catalogue discovery once the next full batch
  is unavailable. Fill that place from search if the scan finds nothing.
  If the ranking changes, a position can represent another service.
* Read at most two catalogue windows per cycle, at most 300 rows combined.
  A ranking of five or more allows one window after each rotation.
  On a full output list,
  save the next unread position, even in the middle of a page.
* Check the effective offset, limit, total, row shape and expected
  length before consuming a page. A transport error or malformed result
  holds progress. A smaller aligned retry can follow an oversized response.
  Losing the end of the list after a shrink starts a fresh pass next time.

Coinbase [documents rounding of limits and offsets](https://docs.cdp.coinbase.com/api-reference/v2/rest-api/x402-facilitator/browse-the-catalog).
Asking for 100 rows starting at 99 can return the window starting at 0.
An aligned sequence uses a different width for each read.

| Requested offset | Limit | One-based positions | Compare with the preceding window |
| ---: | ---: | ---: | ---: |
| 0 | 150 | 1–150 | none |
| 140 | 140 | 141–280 | 10 |
| 270 | 270 | 271–540 | 10 |
| 520 | 260 | 521–780 | 20 |

The reader compares ordered resource addresses in the shared part.
It rechecks a changed overlap, and flags changes to the reported total.
It retains a hash of this overlap for the next read. The scan can miss a
change outside the overlap. Metadata can change at a stable address.

## Reading a result

`coverage` measures progress through the reported positions in this pass.
`last_complete_sweep_at` records the last end reached without a detected
change. No snapshot token is available. `snapshot_verified` stays false,
including at 100% progress. An old end timestamp may survive a failed
later read. Check the current `scan_state` as well.

| State | Interpretation |
| --- | --- |
| `ready`, `in_progress` | The scan can continue. |
| `ranked_only` | The last run filled all places from ranked search and left catalogue progress alone. |
| `fetch_failed`, `invalid_page` | The page could not be checked. |
| `catalogue_shrank` | The saved position is no longer available. |
| `end_changed` | The scan reached the end and detected a change. |
| `end_offsets`, `empty` | The scan reached the reported end. An undetected move is still possible. |

No result grants permission to contact a seller, retry a purchase or
apply for work. The independent qualification and opt-out rules still
apply. Previous unversioned progress restarts once.

## Test it offline

Run from `live/guild` with the project's test dependencies.

```sh
python -m pytest tests/test_bazaar_progress.py tests/test_bazaar_coverage.py
```

In one example, two views have 458 positions each. A message moves from
position 151 to 150 between reads. Ordinary adjacent pages miss it and
return 458 unique rows. The overlap detects this case. Move the same
message from 402 to 42 while keeping positions 141–150 identical and the
reader can still miss it. Even a verified snapshot captures only one
instant. Before acting on a missing receipt, check whether the recipient
can still accept or finish the original request.

In a fixed 52,539-row simulation with ten matching positions, the earlier
reader returned nine. This reader returned ten. The cost depends on the
distribution of matches. This example took 282 catalogue reads over 225
cycles with 59,050 requested positions including overlap. The earlier
reader made 526 reads over 176 cycles with 52,600 requested positions.
A full semantic result set can also add one catalogue call per rotation.
These are simulated counts, with no estimate of real buyer demand.

The scan favours three new positions per repeated position when it can.
It spends a smaller window when the output limit interrupts a dense page.
Fixed windows capped at 150 took 510 reads over 255 cycles with 65,000
requested positions in the same test. The number of cycles matters when
work runs infrequently. Keep using direct semantic search for urgent jobs.

## Which results get considered?

The catalogue fallback looks for a named operation in the visible title,
description or URL path, with a word boundary on each side. It treats
spaces, hyphens and underscores alike. A search for `test` used to find
`latest` prices. Examples in payment metadata can also contain the words
without offering that operation. Ranked search can still return synonyms.
Neither route verifies that a service works.

In a four-cycle replay of three frozen search results, repeatedly taking
the first five exposed 15 of 36 ranked entries. The rotation exposed all
36, with four extra catalogue reads over the 12 search calls. Sampling
the catalogue on every pass also exposed all 36 and used 12 extra reads.
This measures candidates returned to the next stage. The results can
include the same provider through multiple endpoints.
