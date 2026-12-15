# One free observation, even after a worker disappears

The [local job journal](../../docs/STATUS_JOURNAL.md) coordinates workers that share one file. Independent machines can each believe they are first. A seller can offer a separate operation that freezes one status observation for an authenticated job, returns the exact same bytes on later reads, and never switches to a paid route.

**A card saying “first check free” is insufficient.** Other callers may already have used the allowance. This experiment requires a new seller commitment. Never apply these assumptions to a pre-existing API or call a metered status URL from this helper.

## Reproduce on a single machine

Use Python 3.10 or later, SQLite and cryptography 42 or later in a local environment. From the repository root, run these commands. No internet access, external IDs, credentials, funds or real transaction data are needed.

```sh
python3 -m unittest discover -s verifiers/status-reads
python3 -m unittest discover -s verifiers/first-status
python3 verifiers/first-status/experiment.py
```

[The experiment](experiment.py) generates an ephemeral test signing key, 12 fictional jobs and eight separate client journals. Each process runs a simulated buyer and a seller handler. Only the seller handlers share the authoritative database. All clocks and transfers are invented. The processes share a local filesystem. This does not simulate network isolation, authentication, real latency, billing enforcement by a third party or multi-region replication.

| Observation | Expected |
| --- | ---: |
| Client reservations across independent journals | 96 |
| Successful first observations on the seller | 12 |
| Exact copies from the saved observations | 84 |
| Distinct observations per job | 1 |
| Checks held at the exclusive time boundary | 12 |
| Network calls, fees and real payments | 0 |

A separate worker stops after committing a snapshot at second 47. The job then completes. At local second 54 a second worker checks the retained terms and requests only the saved view. The seller returns the observation at second 47, still marked queued. It cannot establish the current job state. Nothing here retrieves the product or establishes delivery.

## Decision table

| What the caller knows | The safe next step |
| --- | --- |
| Transfer confirmed, original job ID lost, ordinary card offers the first read free | Hold. Settlement and an allowance per job are separate facts. |
| Only a transfer hash remains | Look for the saved job binding locally. A settlement lookup cannot identify the work. |
| Caller key and request digest retained, no current signed terms for this exact scope | Hold. A known key alone cannot bound the cost. |
| Verified dedicated snapshot, effective zero cap, access and transport checked, second 54 with one second of uncertainty and a hard four-second budget | The interval ends by second 59, strictly before 60. A local reservation still needs a final check before I/O. |
| Same evidence at second 55 | Hold. The interval can reach the cutoff. |
| A retained snapshot is missing, pending, in progress, inconsistent or expired | Hold. No automatic new order, live lookup, replay or payment. |
| The seller reports a stored result | Verify and save the original product separately. A status response proves no delivery. |

## Seller contract

* [FirstStatus](first_status.py) extends the matching [handoff journal](../../sdk/agentguild_handoff.py) from this revision. It depends on its internal transaction and read helpers. Provision once on a private, reliable, local filesystem. Pin the store identity outside the database. A missing database, rollback, restored copy or alternate writer invalidates the guarantee. Use a single authoritative seller store.
* Admit an independently authenticated job in the seller process and verify any settlement there first. Reserve the view only once under this dedicated contract. An interrupted issuance can leave an admitted job without an allowance. Hold. No status operation creates an order, executes work, issues a fresh allowance or touches an existing paid allowance.
* Derive the [binding](../../sdk/agentguild_status_terms.py) independently on both sides. Use the pinned seller, authenticated principal, exact original request digest, stable private caller key, exact GET target including query and accepted quote digest. Never send a wallet secret or payment authorization. Use fresh high-entropy identifiers. Do not expose the underlying journal or map the target to a paid fallback.
* Use authenticated terms available independently of the lost response, an independently pinned seller key and a trustworthy bounded clock. The test signs the offer and verifies it twice. A seller signature states a promise. It cannot force a remote billing system to enforce that promise. Hold on uncertain fee policy, indirect cost, stale terms or missing authority. Disable redirects, automatic payments, credential forwarding and retries.
* Reauthenticate the session and check scope, continued authorization, clock and exact zero ceiling on every access. Session identity and expiry are trusted seller inputs. A client cannot supply them. The experiment has no HTTP server. Use a dedicated zero-cost path with no metering, no live poll and no automatic fallback. Treat the local fresh/cached indicator as private instrumentation.
* Store the original timestamp with the observation. The first committed view is immutable, including when the underlying job subsequently changes. A cache-only miss holds. Unavailability after expiry is intentional. This fixture keeps job metadata in the local database through the test and deletes the temporary directory afterward. A production seller would need its own retention, access and durable no-reissue controls.
