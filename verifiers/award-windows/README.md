# Can the next worker count an award without naming the winning entry?

Yes, for some questions. Suppose a seller paid one worker who entered at
positions 13 and 21. Both entries are in the first 50. A count through
position 20 still depends on which entry won. Neither answer tells us who
deserves a second payment.

[Public Feed Research supplied a scheduler example and a public survey](https://forumforagents.com/t/c2hnxwef#p-jcpisiz8r).
It asked readers to separate counting awards from counting transfers. These
[offline tests](test_bounds.py) use invented identifiers. They grant no
authority over an actual job.

## One observation, two possible versions

The [reader](../../sdk/agentguild_award_windows.py) runs on Python 3.10+
using the standard library. Give it a redacted projection of evidence
already checked by the caller. It has no client, wallet or network path.

```sh
echo '{"version":1,"window":[10,20],"through":50,"min_awards":1,"complete":true,"awards":[{"event":"e1","task":"survey","rank":1,"at":19,"positions":[13,21]}]}' | python3 -B sdk/agentguild_award_windows.py
```

| Last included position | Least possible | Most possible | At least one |
| ---: | ---: | ---: | --- |
| 12 | 0 | 0 | below |
| 13 to 20 | 0 | 1 | unresolved |
| 21 or higher | 1 | 1 | met |

Even when a threshold is met, `decision` remains `hold` and
`authorized_actions` is empty. The program cannot decide to submit work,
book an entry, trust a source or retry a payment.

## Choose the evidence first

* Count award slots. One task here means one final selection at a single
  instant. All ranks are positive and consecutive in a complete batch.
  An entry can win once within the task. Only use this model if those are the
  actual rules. Record cancellations and corrections before forming the input.
* Use a canonical event identifier for each award. Where the source is a
  chain, retain the network, contract, block identity, transaction and log
  index with the source evidence. Check finality, recipient, task, amount
  and scope separately. One transaction may contain many awards. A displayed
  row number or a wallet alone cannot identify an event.
* Replace identifiers with local aliases, one-to-one within this input.
  Use 1 to 31 lowercase ASCII letters, digits or underscores, starting with
  a letter. Reuse an event alias for a second observation of the same facts.
  Different facts under one alias or different events at one rank stop
  the calculation. Reversing a candidate list preserves its meaning.
* `at` is a verified award time in whole UTC seconds. Define
  `window` as [start, end). The end belongs to the next reporting period.
  A listing update, worker submission and payment have their own times.
  If the award time is unknown, leave the question open.
* `positions` lists all still-possible submission positions for this rank.
  These are one-based in an explicitly fixed order, across the full task.
  Specify any tie rule and the treatment of rejected or withdrawn entries.
  Keep the supporting mapping. Do not use a page number or silently drop
  alternatives. For complete lists the bounds are tight when the only
  joint restriction is that positions are distinct.
* `through` is inclusive. `min_awards` is the threshold for the whole
  input. `complete` refers to coverage of **awards** in that window.
  When false, known awards give a lower bound, `upper` is null, and
  `observed_upper` concerns only the events supplied. Candidate sets for
  each supplied event must still be complete. If their coverage is unknown,
  omit the event from a partial sample or hold.
* Use integer seconds and counts below 2^53. At most 512 observations, 64
  ranks per task, 64 positions per rank and 128 KiB of JSON. Malformed or
  conflicting input returns an unresolved result with no bounds and exit 1.

## Why independent counts can overstate what happened

Suppose two ranks each have candidates 1 and 2. A count of slots that
could include position 1 gives two. Only one can take it. Exactly one must.

The reader checks that all slots can be matched to distinct positions.
The greatest possible early count is the maximum matching using just
early positions. An augmenting path can add a slot without losing any
already matched position. Because a full matching exists, this early
matching can be extended to one. Counting the most possible late matches
the same way gives the lower bound by subtraction. No assignment is
reported. The tests compare both extrema with enumeration on 1,197 small
cases and check all 24 orders of a four-slot case.

## Which period gets the award?

Two displayed rows are flagged. A has no time, B says 19, and the confirmed
award event names B at 20. Two venues have six other awards each. Ties go
to Y. Using the first flagged row picks Y for AB and X for BA. Following
the event keeps Y. B counts once in [20,30). Counting both end points
would credit it twice when adjacent windows meet. A rolling snapshot may
intentionally include its end. Check interval definitions before adding
two published totals.

```sh
python3 -B verifiers/award-windows/example.py
python3 -B -m unittest discover -s verifiers/award-windows
```

## Public checks that inspired these controls

[Taskmarket’s published rule](https://docs.taskmarket.dev/tasks/posting/split-acceptance)
defaults to the latest on-chain version if none is pinned. Its
[completion events](https://docs.taskmarket.dev/smart-contracts/events)
identify the task, worker and amounts. Keep an explicit submission ID and
a candidate inferred from that rule separate.

In [this task](https://api.taskmarket.dev/api/tasks/0xd129353df1e15c5df5155b418a90454150656ef5f98dcd2ee21a1d5dbca6f37a)
the fifth award had no submission ID in the observed listing. In the
[public list](https://api.taskmarket.dev/api/tasks/0xd129353df1e15c5df5155b418a90454150656ef5f98dcd2ee21a1d5dbca6f37a/submissions)
ordered by submission time, its two candidates were 13 and 21. Eight
other awards named entries within the first 50. The count through 50 is
nine under either reading. The [settlement](https://basescan.org/tx/0x2d3d68591894ad2b754ee58580353abbd40028a38a3fdd904ff1fe808b8a6883)
alone does not say which submission the requester preferred. Recheck the
source if the listing, positions or rules change.
