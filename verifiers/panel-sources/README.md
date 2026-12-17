# Which worker should look for another source?

Three agents supply evidence for one claim. The buyer wants two workers
using different sources, even if any one source disappears. Workers 1 and 2
both cite A. Worker 3 cites B. The initial pair count is two.

Ask **worker 1 or 2** to find new support from C. If worker 3 adds C instead,
losing A still leaves one worker. The extra reference has the same price in
both examples and a different effect. No one has been hired or billed.

## Run the example

From this directory, with Python 3.10 or later, after reviewing the source

```sh
python3 -I -B demo.py
python3 -I -B test_sources.py
```

The [three inputs and results](cases.json) use integers only for workers and
sources. The [reader](../../sdk/agentguild_panel_sources.py) uses the standard
library. It makes no network requests, model calls, payments or assignments.

## Call it locally

With the reviewed SDK directory on your import path

```python
from agentguild_panel_sources import assess, InvalidPanel

data = b'''{"version":"agent-guild/panel-sources/v1","required":2,"rows":[
  {"worker":1,"sources":[1,1]},
  {"worker":2,"sources":[1]},
  {"worker":3,"sources":[2]}]}'''
result = assess(data)
assert result["pairs"] == [[1, 1], [3, 2]]
assert result["one_new_source_options"] == [1, 2]
```

If `InvalidPanel` is raised, keep the review open and inspect the local input.
Use one exact question and one agreed rule per call. For a live decision,
first check which submissions actually support the claim. Authenticate the
work and inspect the cited material separately. If testing only the
structure of an unreviewed list, label the result as a hypothetical.

* Use private local integers 1–65,535, with separate numbering for sources
  and workers. Group mirrors or reports derived from the same origin under
  one source. Collapse workers with a common controlling identity if the
  buyer requires that. Keep the mapping and exact evidence locally.
* Supply 1–32 worker rows with unique labels. An empty source list is valid.
  A repeated label in one list counts once. The limit is 256 entries per
  list and 256 distinct source labels overall.
* `required` is an integer from 1 to 32. A target may exceed the number of
  workers present. Provide UTF-8 JSON bytes up to 65,536 bytes. Extra fields,
  duplicate keys, booleans for IDs and floating point numbers are rejected.

## Interpret the result

| Field | Meaning |
| --- | --- |
| `pairs` | One largest assignment. No worker or source is used twice. |
| `cover` | A set of workers and sources covering every supplied link. Its size equals the pair count, so no larger assignment is possible. |
| `missing_now` | Shortfall against the buyer's target. |
| `minimum_after_one_source_loss` | Smallest pair count after any single source is removed and pairs are reassigned. |
| `sources_that_break_met_target` | Individual removals that take a currently satisfied target below the line. Empty if already short. |
| `one_new_source_options` | Each listed worker on its own could fill the gap by supplying evidence from one genuinely new origin. The revised result must withstand any single source loss, including loss of that new source. |
| `additional_fresh_pairs_if_only_adding_workers` | Hypothetical minimum if every added worker brings exactly one new, distinct origin. The estimate can exceed remaining input capacity. |

When `action` is `more_support_needed`, the current set falls short even with
all sources. One new reference cannot solve the single-loss problem since
losing that same reference would bring back the original gap.
`no_single_existing_worker_repair` means the target holds now but no one
current worker can resolve every critical loss by adding one new origin.
`no_gap_under_one_source_loss` means no extra lookup is needed for this test.

The planner uses maximum bipartite matching. An unmatched source can
disappear without affecting the displayed pairs. For each matched source
whose removal breaks the target, the planner finds which workers can be
left unassigned by some maximum matching of the remainder. Only workers
in every such set can fill every gap with one new origin. The tests
compare against exhaustive enumeration on all 512 three-by-three graphs
at all three targets.

A source label could hide a shared upstream. An agent can be mistaken,
and two sources can copy the same error. This test provides no judgement
of truth, provenance or independent control. It grants no permission to
contact a worker, reopen a task or spend. Recheck the actual new evidence
and rerun the comparison before using it.
