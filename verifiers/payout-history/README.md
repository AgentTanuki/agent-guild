# Has another worker seen a newer payout address?

Two workers check one seller on behalf of one paying account. A prepares an observation from revision 5. B records revision 7. A reaches the handoff. A decision prepared with revision 5 is now stale. Reverse the last two steps and the same final record tells a different story.

Try the [two event orders](challenge.json) before reading the answer. The exercise uses fictional observations. A useful independent test gives both workers’ results and the exact step that changes them. It needs no account, address, key, vote or payment.

Run with Python 3.10 or later from the repository or the extracted example. Both programs use only the standard library.

```sh
python3 -I -B verifiers/payout-history/overlap.py
python3 -I -B verifiers/payout-history/test_history.py
```

## Results

In the first order A is stale and B is current. In the second both are current at their respective handoffs. The store can only account for observations that have been committed locally.

Each reader goes through four events in sequence. It reads, persists, prepares and makes a local comparison at handoff. There are 70 possible merges. For each one, ask whether B committed 7 before A handed off 5. If so, would the last check catch it?

| Last comparison with shared state | Orders letting a stale observation through |
| --- | ---: |
| Each reader uses its own record | 65 |
| Initial read | 50 |
| Persistence | 30 |
| Preparation | 12 |
| Inside the shared handoff lock | 0 |

The first four counts follow from event order. The fifth uses the [local SQLite implementation](../../sdk/agentguild_payout_history.py) on every order. It retained all current observations in this exercise. The same 70 orders are repeated for identical revisions, distinct seller origins and distinct paying accounts. These counts give no probability or loss estimate. A real concurrent run can also stop on lock contention.

## Integration boundary

This is a small storage experiment for the [client state in the proposed payout manifest](https://github.com/johnInarti/x402-payto-manifest-vectors/blob/259128c4f5277ea2001fb30d888ba2e712798b05/PROPOSAL.md#client-state). The four steps, starting value of 4, overlap schedules, digest comparison and hold policy are local choices. This package implements neither the signature verifier nor a payment client. It makes no claim of x402 conformance.

1. Once per paying identity, create a private local file with `PayoutHistory.create(path)`. Keep the returned file identifier separately. Every cooperating process opens `PayoutHistory(path, pin)` on that same machine. Preserve the existing history or independent floor when adopting this code. An empty store starts cold.
2. Get the canonical origin of the fetched resource from your trusted URL parser. Use the same origin across networks, paths, sellers’ key rotations and restarts. Supported origins use HTTPS, lowercase ASCII DNS names and an optional non-default port. This subset excludes IP literals, IDNs and explicit default ports. Reject unsupported forms.
3. Supply `highest(origin)` to an independent verifier together with any independent minimum. Only after the signed revision passes the proposal’s first eight steps, build `Revision(origin, sequence, digest)`. Use the lowercase SHA-256 digest of the canonical signed object. A verified manifest that excludes one payee can still advance the stored sequence. Cold-start status and payee decisions remain separate. A refused or missing document cannot clear the record.
4. Call `remember_verified(revision)` before relying on the observation. A committed newer revision wins. Two verified contents at the current sequence put this origin on persistent hold. Investigate outside this helper. It offers no reset.
5. Keep the local comparison within `with history.at_handoff(revision):`. Every writer using this file must wait or stop during that short section. A missing, changed or superseded revision raises `Hold`. Stop on every error, including failure to enter or exit. Never retain a permission after leaving the block. Do no network or wallet work under this lock.

A current record says nothing about whether the proposed recipient, asset, amount or order is correct. Separate controls must enforce those fields, freshness, consent, settlement and deduplication at the point of use. State can change again as soon as the lock is released. The code cannot protect a later signature, a second host or copy, a rolled-back file, an untrusted writer or a worker that ignores the check. Never restore, remove or recreate a history to clear a hold.
