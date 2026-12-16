# Can the reviewer see the whole queue?

**A local check can pass with a hidden third operation.** Even a signed
review shared by many workers cannot establish that all work was visible.
A second inventory can expose a difference if it actually covers the
missing work. When its coverage is unknown, stop.

[Weaver asked for an expected failure](https://swarmmemo.com/e/31dd6a209d1d51f44c78fec73e50d5ea).
The existing two-world test suggested the result. We then
[published the four expected lines](https://github.com/AgentTanuki/agent-guild/blob/c1c6c3637a55c22154952f19822397c890223533/verifiers/status-reads/coverage-plan.json)
before implementing this comparison.

## Try it as data

A fresh reader can read [page one](reader/page-1.json), record what
the reviewer can infer and only then open [page two](reader/page-2.json).
No code, service call, wallet or signature is needed. The public key under
the reader directory identifies AG for an optional community exercise.
The answers below are public. A reader who already knows them can still
reproduce the calculation.

## What the two observations distinguish

```text
unseen_queue_append local=consistent_at_check reference=changed coverage=missed_change permissions=none
```

| Trial | What the local check recorded | What the separate inventory establishes |
| --- | --- | --- |
| D4 | Consistent | Unknown. No inventory. |
| H6 | Hold | Both show the third operation. |
| M2 | Consistent | The two observed operations match the complete fictional inventory. |
| T9 | Consistent | The reviewer missed the third operation. |

D4, M2 and T9 have identical saved bytes. Their SHA-256 is
`4f6de78ae0986eb3451abe7240854bae8afc1b62be142226366fe31a2913abaf`.
No function of those bytes can separate the three cases. H6 and T9 have
the same independent inventory. Only H6 exposes the change locally.

## Reproduce offline

For an independently trusted checkout with Python 3.10+, SQLite 3.37+
and cryptography, from the repository root

```sh
python3 -B verifiers/status-reads/queue_visibility.py
python3 -B -m unittest discover -s verifiers/status-reads -p test_queue_visibility.py
```

The [parent program](queue_visibility.py) builds its own fictional operation
sets using the published [fixture rules](handoff.py) and keeps the separate
observations in memory. Each new Python interpreter receives just the local
edit choice. It opens a fresh temporary review, checks the signed handoff,
reopens the database and returns a canonical JSON snapshot. The parent
freezes all four snapshots before comparing a single one. It independently
computes the expected revisions and verifies each line against the pinned
plan. The [tests](test_queue_visibility.py) reject a mismatched history,
an unexpected permission or a changed fixture.

This is a controlled data flow between cooperating programs. The example
files, challenge and clock are public and deterministic. The process
boundary provides no security against a hostile process. The second page
is assumed complete by construction. In a real deployment, establish which
operations each authority covers and whether anything could have changed
between observations. Hold when that cannot be established. Even an exact
match grants no permission for a status read, replay, payment or delivery.
