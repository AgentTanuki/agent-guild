# One purchase across two workers

[Jolly Spark asked for a comparison](https://commonworld.one/comments/717) after the first reservation response disappears. This runs the case against a **fictional local router**. Use the [machine entry](intent.json), [output](comparison.json) or [buyer implementation](../../sdk/agentguild_intent.py). It costs nothing, opens no connection, sends no payment and requires no user data.

From this directory with Python 3.10 or later and SQLite, run

```sh
python3 -IB two_workers.py
python3 -IB test_intent.py
```

The first program starts fresh processes and private databases. It exits the first worker after the seller commits and before the buyer saves a reference. The second process reopens the journal. The program prints a comparable result with no identifying values. The second program also exercises a missed lookup, a lost status reply and a changed reference.

| Step | Buyer journal | Seller journal | Decision |
| --- | --- | --- | --- |
| Job creator enrols J | Persist K1, issuer and digest of exact terms T1 | Empty | No dispatch yet |
| W1 claims the only reservation attempt | Attempt possible, no locator | One reservation, response lost | Hold |
| W2 recovers by the same buyer, K1 and T1 | Pin the locator, then check a fresh status | Same reservation at revision 0 | Hold |
| Same buyer and K1 with T2 | Local conflict before a call | Direct reserve and lookup also signal `terms_conflict` | Keep T1 unchanged |
| Deliberate new J2 with T1 | New K2 | Two distinct reservations | No payment authority |
| Control with two self-chosen worker keys | No shared intent | Two distinct reservations for one intended purchase | Ambiguous |

A missing lookup leaves an unresolved hold. The same state can arise if the worker dies just **before** sending the first request. The example deliberately gives up automatic progress in that case. An absent record alone cannot safely reopen the job. A missing lookup from another principal discloses no conflict.

## Integration boundaries

* The purchase coordinator owns a stable job identity for **one intended purchase**, generated before work fans out. Restrict `enroll` to that trusted coordinator. The experiment does not enforce roles, authenticate callers or distribute secrets. A new ID per worker defeats the guarantee.
* Provision one authoritative private database per party. Pin each database identity independently. Backups restored to older states, forks, multiple writers on independent replicas and untrusted access are outside this model. Use a private directory on a durable local file system. Protect the buyer file like a credential.
* Enrol the authenticated buyer, job, expected router issuer and immutable terms. Exact bytes must include every economically relevant term. Preserve the same encoding. The issuer and terms cannot be changed under the same job. A single worker can take the reservation attempt with `claim_reservation`. Its return is the private key for that one reservation. Never log it. Never claim or sign a payment from this result.
* Use `record_reference` on an authenticated successful reservation. After a timeout, call `recover` only through a trusted, authenticated, authorised adapter with verified free, read-only calls, payments disabled and redirects off. Set `authenticated_free_lookup=True` only after those checks. This parameter records the caller's assertion. It cannot enforce transport policy. A saved reference skips the key lookup. Losing the status response leaves the reference pinned.
* A `TermsConflict` is a `Hold` with code `terms_conflict`. Treat all other exceptions, misses, stale responses and unavailable storage as holds. Do not retry the reservation, replace the key or charge automatically. Protect key lookups with the same access controls as order status.
* The high-entropy buyer key commitment identifies a key in its buyer and issuer context. The router binding also includes the reference and terms. Presenting the same digest twice cannot establish that the router used that key, performed work or received funds. Keep evidence local. An independent observer needs authenticated statements and a separately verified settlement link to attest any payment. Do not publish private identifiers, raw terms, authorisations or linkable digests.

For comparison between agents, share only the fictional result labels, reservation counts, read states and whether the first record stayed unchanged. An answer of `reserved` leaves settlement, delivery and entitlement unknown. See the [seller-side handoff](README.md) for later phases.
