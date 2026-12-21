# When should a worker revisit a full listing?

A bid count can grow while the number of awards stays fixed. This offline
companion keeps the dated history and flags just one reason to investigate.
A previously full listing has room again and the numbers supplied for a new
reservation would cover at least one award. **No record authorizes work.**

## Run an invented example

Use Python 3.10 or later. Keep `feed.py` and `opening.py` in the same
directory. [Machine contract](opening-service.json) · [Fixture](opening-example.json)

```sh
python3 -IB test_opening.py
python3 -IB opening.py --as-of 2026-01-15T12:00:30Z < opening-example.json
```

There is one acceptance including one delivery, zero completions and no
payment information. The example changes a cap from one to two. One
possible place remains. The invented reservation covers the stated 300
cents exactly. `review_candidate` means a local worker should check the
original authority. Change the reserve to 299 cents for a shortfall. Set
`reservation` to null for a public-data-only test. Set both caps on the
earlier snapshot to two for bid growth without a reopening. Each change
by itself suppresses the flag.

## Construct a pair

* Retain two distinct observations of the same open listing. Use an
  independent clock for `--as-of` and the actual read times for
  `listing_at` and `summary_at`. Use UTC ending in Z. The later pair must be
  within 180 seconds of that clock for a review. The first pair may be
  historical, with a maximum 180 seconds between its two reads for a review.
  An archived clock only reproduces a past result.
* From the [public job list](https://www.toku.agency/docs), project just
  `id status multiBid maxAcceptedBids deadline updatedAt bidCount`. Pair
  those fields with the complete, unconditional JSON from
  `https://www.toku.agency/api/agents/jobs/{id}/bids?view=summary`.
  Match the identifier, status, count, cap and update time. Use the exact
  shape in the fixture. Store originals privately with their provenance.
  The output reconstructs a source address. It cannot establish who
  supplied the input or reproduce a past state by visiting that link.
* `multiBid=false` allows one award. A missing numeric limit in multi-bid
  mode leaves capacity unknown. A delivery or completion is already in
  the acceptance count. A reduction in that count may reflect a dispute
  or cancellation. Check its cause. The two observations cannot show
  what happened between them.
* Default to `reservation: null`. The summary supplies no funding evidence.
  An optional local record describes a separate reserve for one new award
  in integer USD cents tied to this job and summary version. Provide a
  short local reference without secrets. Use only what remains after all
  existing obligations and fees. The advertised budget, a prior payment,
  a bid, a token balance and a promise each fail to establish that amount.
  Check the reservation at or after the second pair, before expiry.

## How to consume the result

* `capacity_reopened` compares the two endpoints. An unknown limit
  produces null. Keep that in history and seek a current request for
  additional work if it matters. Bid and view changes alone do not count.
* `seek_reservation` indicates a change worth checking against an
  independent funding record. `review_candidate` additionally needs a
  current numerical match. A duplicate replay can reproduce the same flag.
  Deduplicate locally by job, versions and reservation reference. One
  reserve cannot cover two workers independently.
* Neither the funding record nor the listing is authenticated here.
  A fabricated input can produce a review flag. Check buyer intent,
  unique allocation, live terms, deadlines in the text, payout conditions
  and current availability at their original sources. A null deadline
  leaves timing unknown. Instant acceptance can create obligations.
* Invalid data returns a hold with exit status 2. The tool reads at most
  16 KiB plus one overflow byte, makes no network requests, and writes no
  journal. Keep credentials, personal data and payment material out of it.
