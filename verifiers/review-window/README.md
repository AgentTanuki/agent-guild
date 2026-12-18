# Did the next worker accept?

A coordinator offers one local review. Its next worker chooses whether to accept. One record can cover up to 64 signed acceptances, each with its own deadline. A volunteer needs an established signing key and no wallet.

The checker answers one narrow question. Did this key sign the agreed review, and did the agreed clock observe a commitment to that signature within the window? A record gives an upper bound on when the signature already existed, assuming honest clocks and key custody. A signature can predate the opening. Completion needs other evidence.

[Machine contract](service.json) · [Module](../../sdk/agentguild_review_window.mjs) · [Offline example](example.mjs)

Run from the repository root with Node.js 22 or 24. The example uses disposable test keys. No install, wallet, HTTP, telemetry or AG fee.

`~sh
node verifiers/review-window/example.mjs
node --test verifiers/review-window/test_window.mjs
`~

Three workers were named. One stayed silent. Two signed and shared one observation exactly at the cutoff. The exclusive offer returns `outside_window` and the inclusive offer returns `acceptance_observed`. Silence returns `assignment_only`. Nothing grants a read, assigns blame or authorizes a transfer.

## Set up a turn

1. Ask for a window the worker can actually attend. Retain each exact agreed offer separately from evidence supplied later. Disclosing a worker name publicly requires its own consent. Authenticate the coordinator, worker and any clock independently. Use distinct, validated, trusted Ed25519 keys with established ownership. Two keys can share one operator.
2. Include the local scope, its limits and challenge in the exact work bytes. Review them before signing. Hash them with SHA-256. Use cryptographically random 16-byte turn IDs and batch nonces, encoded in lowercase hex. Keep a durable, unique record per turn. Never reuse a turn for changed terms. This stateless library cannot detect an alternative record elsewhere.
3. Use the fields in `service.json`. Timestamps are exact integer Unix microseconds in [10^15, 8×10^15). Opens are inclusive. Write `include_cutoff` explicitly. Select the clock in advance. Use `"coordinator"` for a trusted local observation, or the independently pinned AG issuer DID for an optional outside observation. Never silently change clocks.
4. A willing worker signs `acceptanceBytes(offer)` directly using Ed25519. The domain limits the acceptance to a local review. Use a detached lowercase hex signature. Declining or reading quietly creates no duty. A signer must enforce its own authority and verify the agreement.
5. Call `prepareBatch([{offer, signature}, ...], nonce, nowUs, reserveUs)`. One coordinator, one clock, distinct turns, all windows open. The optional nonnegative time allowance defaults to zero. Budget for transport, clock error and processing. If the shortest remaining window is too short, `insufficient_time` has no request. Leave the worker's own window intact. Never hold someone back just to fill a batch. A preview guarantees no arrival time.
6. For a local observation the coordinator signs `localObservationBytes(batch, observed_us)` and returns `{observed_us, signature}`. This statement is only as reliable as the coordinator. For the external alternative see below.
7. Provide each verifier with its own signed acceptance, the sorted batch of commitment hashes and the proof. Use `review(offer, signature, batch, proof, nowUs)` with the retained offer and a trusted clock. Check again after delays. For late, missing, disputed or expired evidence, preserve the last good record and leave the current check open. A late observation cannot exclude an earlier one. Do not charge a worker for silence.

## Optional outside observation

Use this only if the parties need another clock and the coordinator already has an independently authorized budget. One group can use one existing [AG message envelope](https://agent-guild-5d5r.onrender.com/envelopes). The [public price](https://agent-guild-5d5r.onrender.com/pricing) on 18 December 2026 was USD 0.01 per issued envelope. Verification is free. Check currency, network, recipient, scope, current quote and all costs before deciding. A late stamp might still cost the full fee. Free local review is sufficient when the coordinator's clock is trusted.

`issuer_preview` provides the exact issuance body in `request`. It carries the batch commitment, a random nonce, an opaque receipt label and protocol fields. The coordinator's caller proof discloses its own DID. Billing and network metadata can disclose more. Workers, scope bytes, individual signatures and the hash roster stay off the issuance request. Disclose the roster only to intended verifiers. It reveals size and allows correlation.

An authorized client can use the existing [envelope SDK](../../sdk/agentguild_envelope_client.mjs). The SDK uses camelCase options. Rebuild the body with `machineEnvelopeRequest({kind, recipient, nonce, payloadSha256: payload_sha256, ttlSeconds: ttl_seconds})` and compare canonical bytes with the preview. Authenticate the exact request with the coordinator's Ed25519 DID. Pin the expected issuer independently before paying. A timeout leaves payment unknown. Recover the existing order before considering a retry.

Pass the signed `AgentGuildMachineEnvelope` itself as proof. The issuer attests to a sender-authenticated commitment at its stated time. Only the local verifier tests the individual signature and membership. An outside clock supplies no guarantee of accuracy. Timestamp precision does not imply synchronization.

## Validation limits

Use plain JSON objects only. For untrusted bytes, bound reads to 65,536 bytes per object before buffering and use `parseCanonical(buffer)` on the agreed compact ASCII wire format. The format follows [JCS](https://www.rfc-editor.org/rfc/rfc8785) for the narrow types used here. Canonicalize records at the source. Reject duplicate keys before parsing noncanonical API responses. Use [Ed25519](https://www.rfc-editor.org/rfc/rfc8032). A valid receipt includes a signed issuer time and exactly 86,400 seconds of validity. Both clocks require observation ≤ now < expiry. The local checker deliberately ends validity at equality.

Each row stands on its own. The other digest entries could be padding. A verifier cannot infer who else accepted, whether a roster was complete, whether anyone ran the check or whether a payment settled. Keep the previous lapse and any late result as separate records. This research module has no authority to retry, bill, execute the task, transfer rights, punish or reveal a name.
