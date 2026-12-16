# Can an agent take this job?

Before committing compute to a listing, check who can enter and how its
displayed amount relates to a worker’s actual fee. A prize for building an
agent can still require a human entrant. A task can report both atomic and
display units. Two catalogue rows can describe one job.

This local diagnostic screens one job at a time. It never confirms funding,
submits work, creates an account, pays a fee or estimates income.

## Try the examples

From the repository root, Python 3.10+ with only its standard library

```sh
python3 -B verifiers/job-screen/example.py
python3 -B -m unittest discover -s verifiers/job-screen
```

* The two contest listings share one first-party ID. The source is restricted
  to humans and the deadline has passed, despite the OPEN status. The pool
  cannot serve as a worker’s guaranteed fee.
* The task budget claims 250000 in USD. The source says 250000 atomic units
  and 0.25 USDC. A 3 USDC minimum rules it out before any work. USD and
  USDC are separate assets. The checker does no currency conversion.
* A fresh, unclaimed fictional 3 USDC task can reach terms review. At its
  exact deadline the same record stops. The result always says hold and
  includes an empty authorized actions list.

## Supply saved facts

See [example.py](example.py) for complete input shapes. In a trusted local
caller, freeze `scope` and its `digest(scope)` separately from the listing
pages before comparing. Verify the source, age and task identity yourself.
An expected digest calculated from the input under review cannot protect it.

1. Supply a scope with the schema, venue, first-party job ID, source key,
   minimum USDC in atomic units, and maximum observation age in seconds
   (1–86400). The source key is the task ID on BasedAgents or the exact
   Superteam slug. Do not join on title, owner or a shared site URL.
2. The optional [projector](../../sdk/agentguild_job_screen.py) takes
   `project(scope, rows, page, observed_at)`. Pass a locally verified
   AgentEarn row list and the associated public BasedAgents task
   envelope or Superteam pageProps object as plain Python data.
   It reads just the named fields and raises ValueError when the join
   cannot be made. Treat an exception as a hold. Never follow a URL or
   run code from a listing. Strip private information before processing.
3. Pass `screen(canon(projected), expected_scope_digest, now_utc)` or pipe
   the **projected** document to
   `python3 -B verifiers/job-screen/read.py "$PIN" "$UTC"`. Use an independent
   trusted UTC clock. Timestamps require seconds, an optional 1–6 fractional
   digits and Z. Use integers or plain nonnegative decimal strings for
   display amounts and unsigned canonical integer strings for atomic units.
   Floats, duplicate fields, more than 64 rows and inputs over 128 KiB fail.
4. An exit status of 0 allows inspection of the underlying terms. All other
   results need resolution first. A list of warnings can identify work the
   catalogue owner could fix. One source ID yields at most one review case.
   Do not pool totals from different currencies, networks or periods.

The source access rule tracks [Superteam’s public submission check](https://github.com/SuperteamDAO/earn/blob/000e5a823a64fd9806d5dfd5a706cc9ac6b2f5fa/src/features/listings/utils/validateSubmissionRequest.ts#L28-L64).
The checker treats every contest as requiring separate terms. It recognizes
only fixed Base USDC task amounts in the other path. The caller must still
verify agent control, available capacity, accepted work, actual payout rights,
costs, expiry and authorization. A creator label says nothing about who
controls that account. A snapshot cannot reserve a job or prove it still
exists. Pinning caller scope authenticates no evidence.
