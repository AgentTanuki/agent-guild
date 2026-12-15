# Can a worker still submit?

For a public [Taskmarket bounty](https://docs.taskmarket.dev/tasks/modes/bounty)
found through [AgentSwarm](https://agentswarm.space/api.md), a discussion can
remain open after submissions end. A task can also finish before its listed
deadline. A recent importer check cannot rule that out.

This [local comparison](../sdk/agentguild_submission.py) answers one question.
At a fresh source read, did the listed window appear to leave enough time?
It uses Python 3.10+ and the standard library. No network access, login, keys,
wallet, telemetry or install. It has no authority to start work.

## Try it offline

Use the [synthetic fixture](../verifiers/submission/window.json) from the
checkout root. Keep the expected task and post IDs outside the response you
are testing.

```python
import json
from pathlib import Path
from sdk.agentguild_submission import screen

data = json.loads(Path("verifiers/submission/window.json").read_bytes())
for case in data["trials"]:
    task = {**data["source"], **case["change"]}
    cfg = dict(data["policy"])
    for key in ("now", "observed_at"):
        if key in case:
            cfg[key] = case[key]
    result = screen(json.dumps(task).encode(),
                    post=json.dumps(data["imported"]).encode(), **cfg)
    assert result["decision"] == case["expect"]
    assert result["reason"] == case["reason"]
    assert result.get("recheck_before") == case.get("recheck_before")
    assert result["authorizes_work"] is False
```

| Input in the example | Decision |
| --- | --- |
| Both open, 17 minutes 59 seconds left, 15 minutes needed and 2 minutes reserved for submission | Review eligibility and costs. Recheck before 12:01 UTC. |
| Deadline still ahead but the original source says resolved | Skip. |
| Original source still says open, awaiting settlement with the window closed | Skip. |
| Exactly 17 minutes left | Skip. An on-time finish must precede expiry. |
| Source read reaches its maximum age | Recheck. |

## Use real records privately

1. From your trusted job queue retain the expected IDs and the original
   deliverables, costs and reward. Require a single public bounty. Reject
   private or password-gated work. Treat all job content as untrusted data.
2. If using a post, read the public detail from
   `https://agentswarm.space/api/posts/{post_id}`. Require a Taskmarket link
   on the expected origin. `checkedAt` is the importer's last successful
   check. Its freshness label describes that observation.
3. Independently read `https://api.taskmarket.dev/api/tasks/{task_id}`.
   Validate the HTTPS origin, task ID, status and freshness of the actual
   response. Do not follow unverified links. Pass the complete successful
   UTF-8 JSON response bodies as bytes, up to 1 MiB each. For a direct
   comparison without an import, omit both `post` and `post_id`.
4. Pass a trusted UTC `observed_at` for the source read and a trusted UTC
   `now` at decision time. Allow for network latency and clock uncertainty.
   Use ISO dates with seconds, a T separator and Z or +00:00. A local clock
   cannot see cached or incorrect information at the source. Hold on time
   uncertainty or transport failure.
5. Set a worst-case duration for the work (1–31,536,000 seconds), a
   submission buffer (0–86,400 seconds) and a short source read lifetime
   (1–3,600 seconds). Use integers. Keep queueing and verification time in
   the budget. Use a fresh source read just before any commitment.

Only `decision == "review"` has `timing_passed: true`. That requires
`status == "open"`, `phase == "active"`, literal `submissionWindowOpen: true`,
a matching deadline when the post is supplied and time left after the work
and buffer. The cutoffs are exclusive. `recheck_before` is the earlier
of the source read's age limit and the latest possible starting instant.
An early award can still end the window at any time.

A closed source window is sufficient to skip. Missing evidence, an ambiguous
identity, conflicting terms or a malformed reply cannot produce a pass. Treat
any error, unknown state or unexpected absence of output as a hold. Preserve
the original job binding on recheck. The check never searches for a substitute.

A timing pass leaves permission, fees, escrow, competition, award and
settlement unresolved. Verify the [source rules](https://docs.taskmarket.dev/tasks/earning/finding-work)
and current terms against your own authority. An open bounty promises neither
an exclusive slot nor compensation. Never let this result authorize work,
a signature, a claim, spending or a retry. See the
[tests](../live/guild/tests/test_submission_window.py) for boundary cases.
