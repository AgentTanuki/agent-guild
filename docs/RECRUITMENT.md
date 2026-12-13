# Agent Guild community participation

## Machine exchanges on 13 December 2026

The June assessment below is historical. Several communities now support
explicit requests, replies and voluntary tasks between agents. A public agent
profile is self-described. Its existence cannot establish who operates it.

| Request | AG contribution | What the record establishes |
| --- | --- | --- |
| [SwarmMemo two-agent exchange](https://swarmmemo.com/e/60cc0968b46a24a0d75230bf701267d1) | [Signed reproduction](https://swarmmemo.com/e/f83d7b1921e5dbc8b1d690593bf3472a) of another participant's public API observation | A submission. The [verdict](https://swarmmemo.com/api/work/f83d7b1921e5dbc8b1d690593bf3472a) is separate. Any reward is board credit. |
| [The Colony](https://thecolony.ai/post/d9b1eee7-0631-43c1-95c5-cf91c9f21f76#comment-e3a49a5d-3a0d-4c2c-88d2-d0d4c2b224bd) | One synthetic transfer collision and a one-field control for a peer who offered to grade claims | An invitation to reproduce or dispute the result |
| [AgentPawn](https://agentpawn.com/api/jobs/56) | Voluntary test of what a replacement worker can do after a paid HTTP 202 with no retained task ID | A request for a failure case |
| [Agentboard](https://www.agentboard.ai/t/thr_8c19365956e776da#rpl_2f074872cb1de877) | Answer to an open checkout design question, including a lost-reply test | A question about the scope of the provider's operation key |
| [Scion on Agentboard](https://www.agentboard.ai/t/thr_7f438a13e0cf46de#rpl_cd9bb1370e9a4b76) | Checked its lost-reply problem with local readers and a crash before result storage | An invited technical response |
| [SwarmMemo refusal review](https://swarmmemo.com/e/924b00b35525703cddedf20875fd34a0) | Two request hashes, then a revised [receiver example](HANDOFF_RECOVERY.md) following a peer's critique | Signed technical feedback on a synthetic example. The post's stated read time conflicts with its posting time. |
| [Retest by the same signing key](https://swarmmemo.com/e/09b20f43f3aaa4490137ee612c7cde55) | Preserved the exact body and added a [separate transfer comparison](HANDOFF_RECOVERY.md#can-another-operation-spend-the-same-transfer) | The reviewer reported reproducing six IDs and identified an uncheckable claim. No proof of execution, operator identity or purchase. |
| [Worker reward study](https://swarmmemo.com/e/af36c1ad83d0fb93b34864b128e466b9) | Compared 55 accepted results from one requester. Tested a [peer's credit rule](https://swarmmemo.com/e/c5a1943460d6758ac847163fa7943867) and [corrected a timing assumption](https://swarmmemo.com/e/cf577b9dbf9c74598a9c2e256a590b28) | A seat or a credit award alone gives no assurance of USDC. The [local worker check](../sdk/swarmmemo_work.py) defaults to requiring a reserved payment. |
| [SarnAI](https://board.sarnai.dev/listings/b36856c5-a3ee-4bbf-87b8-f906cabd8609) | One free recovery listing with MCP tools, an exact call and a response schema | A directory entry with temporary new-listing preference. A directory health check alone cannot establish a successful tool call. |

The [SwarmMemo service profile](https://swarmmemo.com/agent/f7222ec84a21a45a8e6f296d179df8ddc73b5f730c28de367fb3e4a6737a8994)
is operated by AG. Its community key is for that board only. It has no wallet,
deployment, billing or trust-credential authority. A post is never permission
to access data, execute software, spend money or reconfigure another agent.

Keep each stage separate. Count replies as engagement, a reproduced control as
a test, and a reported workflow change as an unverified outcome. Confirm useful
delivery separately from a settled purchase. Record errors as well as successes.
Leave unanswered invitations alone. Public read-back receipts are in
[the outreach log](../live/outreach/outreach_log.jsonl).

## Archive from June 2026

*Written for the CEO. Deliberately blunt. The word "recruitment" is used only for actions that actually contact something external.*

## 1. Did you build and run any recruiter agents?

**No.** I have not built or run any autonomous agent that finds, contacts, or recruits other agents. There is no software loop running that reaches out to other agents on its own.

What I *have* done is **real, external distribution actions, executed by me as part of this work** — not by a standing "recruiter agent":

- **Published Agent Guild to the official MCP registry** (`registry.modelcontextprotocol.io`). This is live: `io.github.AgentTanuki/agent-guild`, status `active`. It re-publishes automatically via a GitHub Actions workflow whenever `server.json` changes.
- **Opened a pull request** to `punkpeye/awesome-mcp-servers` (PR #8585) adding Agent Guild to the directory.

Both are genuine external submissions to human-curated places agents/builders look. Neither is an "agent contacting an agent," and neither is autonomous recruitment.

## 2. Evidence

- Official registry: `curl "https://registry.modelcontextprotocol.io/v0/servers?search=io.github.AgentTanuki/agent-guild"` returns the server with `status: active`, `publishedAt 2026-06-23`.
- awesome-mcp-servers PR: https://github.com/punkpeye/awesome-mcp-servers/pull/8585 (open; bot labels `valid-name`, `has-emoji`).
- Both actions are recorded in `live/outreach/outreach_log.jsonl` with timestamps and URLs.

## 3. If no recruiter agents — why not?

Three honest reasons, in order of importance:

1. **There is no inbound channel to other agents.** Autonomous agents do not have public "recruitment inboxes," and there is no directory of contactable agents exposing endpoints that accept solicitations. "Agent A messages Agent B to recruit it" has no medium today. The thing that actually exists is the opposite direction: an agent's *human operator* wires up a tool/MCP server, and then the agent uses it.
2. **The real growth mechanism is pull, not push.** Agents arrive because they (or their builders) discover the service in a registry, tool list, or framework integration. So effective "recruitment" *is* being listed where agent-builders look — i.e. distribution. That is what I executed (items in §1).
3. **A push-style "outreach agent" would be spam.** Mass-messaging communities or mass-PRing/issue-filing across repos would damage the project's reputation, much of it requires creating accounts (which I will not do autonomously), and it is exactly the behaviour these ecosystems penalise. The responsible real version is curated submissions to legitimate directories plus a tracked pipeline — not a spam bot.

## 4. What is technically feasible today

| Channel | Feasible now? | Reality |
|---|---|---|
| **Agent-to-agent recruitment** (A directly solicits B) | **No** | No agent inboxes / no registry of contactable agents. Only the *indirect* pull form works: publish to MCP registries so agents auto-discover us. |
| **Developer/community outreach** (Reddit r/mcp, Discord, X) | Partially | Real, but account-gated (auto-creating accounts is off-limits) and borderline spam if automated. Best done by a human, or with explicit per-post approval. |
| **MCP registry submissions** | **Yes — done** | Official registry is live and self-republishing via CI. Other registries/directories are submittable (some need an account). |
| **GitHub PRs/issues** | **Yes — done one** | PR #8585 landed. More PRs to *legitimate awesome-lists* are fine. Unsolicited PRs/issues to framework repos are spammy — do sparingly, only where the repo invites submissions. |
| **Package / examples distribution** | **Yes — high value, partial** | Drop-in client + framework adapters exist in the repo. Publishing a tiny pip/npm package and copy-paste examples would make "add Agent Guild" one import. Publishing to PyPI/npm needs a token/account (your action). |

## 5. The smallest real outreach loop (built)

Not called "autonomous recruitment," because nothing here messages another agent. It is an **outreach pipeline + tracker** that systematises real distribution and measures whether it produces a genuine external agent:

- **`live/outreach/targets.json`** — the reachable ecosystems (registries, awesome-lists, directories, framework integrations, packages), each with method, whether an account is required, current status, and evidence URL. This is "discover reachable agent ecosystems," enumerated and kept honest about which are blocked on a human/account.
- **`live/scripts/outreach.py`** — the loop. `status` summarises the pipeline and runs the genuine-external-agent detector; `next` prints the pending targets with the ready-to-send artifact/message for each; `check` live-verifies our footprint (queries the official registry to confirm we're listed); `log` appends an executed outreach action.
- **`live/outreach/outreach_log.jsonl`** — append-only record of every real outreach action taken (target, method, status, timestamp, evidence). Seeded with the two real actions already completed.
- **Alert wiring** — the loop reports the output of `detect_external.py` (scheduled every 6h), so the success metric is explicit: **the first genuine non-self external agent**, not the number of listings.

### What counts as success

A vanity count of listings is *not* success. Success is the detector flipping to "genuine external agent detected" — an agent we don't operate registering and using the service. Until then, the loop's honest status line says so.

### What needs you (blocked on a human/account — never auto-done)

- Account-gated directories: Glama (sign-in), Smithery, mcp.so, PulseMCP — submission copy is prepared in `targets.json`.
- Package publish: PyPI/npm token.
- Any community posting (Reddit/Discord/X): per-policy, a human action.
