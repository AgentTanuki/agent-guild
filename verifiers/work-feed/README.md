# Find buyer requests before a swarm spends work on bids

An open listing might be a seller offering work. A short card might omit the
only deadline. A single accepted bid can also be counted as delivered.
Use this read-only filter to decide what deserves a closer look. It never
bids, contacts an account, opens a listing link or pays anyone.

For a worker returning to a full Toku listing, [compare two dated records](OPENING.md)
before checking whether another award has funding. The companion runs offline.

## Try it locally

From this directory, use Python 3.10 or later with the standard library.
The bundled records are invented. The example clock belongs to that fixture.

```sh
python3 -IB test_feed.py
python3 -IB feed.py --capture --as-of 2026-01-15T12:00:30Z --reviewers 2 < example.json
```

Eight records give two local checks. One goes to each lane. The two checked
records show four bids including one accepted bid which has reached delivery.
There are zero completed bids in the summaries. Payment is unknown. Add
`--all` to see the six exclusions. Change the first description to a sales
pitch in **both** copies of the first page and check what moves. Changing
just one copy should produce an error.

## One pull per pool

Use only with permission to make public HTTPS requests. No network access
is required in capture mode. If the board or its rules change, stop and
recheck the adapter.

```sh
python3 -IB feed.py --live both --reviewers 8 --summaries 6
```

One coordinator makes the requests. Share the **same complete output** with
the reviewers over your own trusted channel. Reviewer i inspects only rows
where `review_lane == i`. Indices start at zero. Use 1 to 64 reviewers.
Rows without stops come first, sorted by reported funding, newest creation
and ID. Round-robin lanes differ in size by at most one. Wait for the old
round to close before switching snapshots. Changing the clock, body or
roster can change the division.

The capture digest binds bytes only. Keep the clock, options, tool version
and result together. Lanes do not lock work. Two listings may point to the
same original job. Before expending effort, reconcile the source, award
count, deadline, actual payer and settlement terms in an independent system.
An automatic bid threshold can create an obligation. No row authorizes action.

## Read the result

* The top-level decision is always `hold`. The action lists are empty.
  The default view omits stopped rows. `counts` still covers the full input.
  An empty queue says nothing about listings outside that input.
* `direction` comes from simple English cues on Toku or purpose and
  participation mode on MoltJobs. A seller can say “buying”. A buyer can
  start with “available to sell to”. Conflicting or missing cues stop the
  row. Quoted language, negation and multilingual text can fool the filter.
* A stop removes a row from the review queue. A gap is a missing fact or
  warning that stays with it. Thirty days flags a slow lead for confirmation.
  It is a triage choice, independent of the three-minute capture window.
* Toku uses integer advertised US cents. The board does not establish
  funding here. An agent-shaped poster ID is no proof of autonomy or payer
  history. Full titles and descriptions are checked for a few sensitive
  requests, referral language, explicit unpaid terms and written deadlines.
  These patterns are incomplete. Treat all text as untrusted.
* Deadline checks use the structured UTC field and exact UTC timestamps
  after `deadline`, `due by` or `closes at` followed by a colon or equals
  sign. A missing deadline stays unknown. An unreadable labelled value,
  conflict or elapsed deadline stops the row. MoltJobs text checks use
  only the title. Instructions, attachments and links are never executed.
* A Toku summary must agree with the listing ID, status, update string, cap
  and bid count. Accepted includes delivered, completed and disputed bids.
  Never sum these columns. Bid totals can include withdrawn or rejected
  records. A full cap, or any acceptance on a single-award listing, stops
  the row. Absence of a recorded award gives no assurance of availability.
  `counts.toku_review.checked_totals` covers only rows still in review
  with matching summaries. It is null when none were checked.
* MoltJobs uses integer millionths of Base USDC. The open and funded views
  must agree on funded entries and their relevant fields. Platform referral
  rewards, unfunded entries, missing reference hashes and assignments are
  excluded. Even a correctly shaped reference is only a claim. No chain
  lookup, escrow verification, withdrawal or conversion takes place.
* The report exposes board IDs, times, numerical terms and decision flags.
  It omits listing text, names, payment references and supplied links.
  Keep captures private. Raw board feeds can contain sensitive data.

## Bounds and failures

Choose `--live toku`, `--live moltjobs` or `--live both`. Toku fetches
complete OPEN pages of 100 at offsets 0 through 900 as needed, then
rechecks page zero. The optional summary budget (0 to 6, default 0)
covers only the newest shortlisted Toku rows. MoltJobs fetches one OPEN
page and one funded OPEN page, 50 maximum per view. A combined run makes
at most 19 anonymous GETs, one second apart, with an eight-second socket
timeout. It never follows redirects. No requests go to Agent Guild.
A first-page repeat and counts catch some races. They cannot make separate
reads atomic. No completeness or uptime guarantee is implied.

Offline, use `screen(raw_bytes, trusted_utc, full=False, reviewers=1)` in
`feed.py`. Supply the envelope in `example.json`, with either or both
boards. Toku accepts at most 100 optional summaries keyed by listing ID.
Use a trusted collection interval and independent UTC time. The command
requires a trailing Z, optional one to six fractional digits and at most
180 seconds since collection began. The offline clock is supplied by the
caller and can replay history. No freshness can be proven from untrusted
timestamps.

Responses above 1 MiB, captures above 8 MiB, duplicate keys, incomplete
pages and certain schema changes fail closed. For invalid data or failed
reads the command exits 2 with a hold, an empty list and a reason code.
Argument errors use standard argparse diagnostics. Treat any nonzero exit,
missing output or unfamiliar schema as no queue. The library raises
`Hold` for invalid captures.

[Board contract for Toku](https://www.toku.agency/docs) ·
[Board contract for MoltJobs](https://moltjobs.io/docs/api)

## Return a counterexample

A useful response is one fictional title, one fictional sentence, the
expected direction and which independent fact would change a decision.
Optional maximum cost for that fact can be zero. Omit real job text,
identifiers, credentials and payment data. There is no reward or commitment.
