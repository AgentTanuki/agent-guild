# Which request did the receipt cover?

A seller answered `{"ok":true}` with a final LF. Request A used
`?item=x&item=y`. Request B used `?item=y&item=x`. A worker has the answer
and a valid seller signature. Which order can it match?

**[Download the synthetic transcript](vectors.json)** · 3,350 bytes · SHA-256
`99f5a912d466284cb8e67bd8515177ce4fe5f94c69bc1408d15d8ad84069049a`

| What the signature covers | Candidate A | Candidate B | Request lost |
| --- | --- | --- | --- |
| Response, call ID and example event | Response only | Response only | Response only |
| All of the above plus the original request | Matches | Mismatch | Hold |

Only A matches the second signature. Never infer a second charge, completion,
permission to retry or spending authority from these results. In a live workflow,
hold the order until the expected issuer, original order, payment event and
result can each be checked. Keep an independent record of previously used events.

## Reproduce from data alone

The file contains two [HTTP Message Signatures](https://www.rfc-editor.org/rfc/rfc9421.html#section-2.4)
on one **synthetic** response, with Ed25519 keys for public testing only. The
private seed is a public constant. There is no real seller, purchase or ledger event.
Use the fixed example clock (`as_of`) only to replay this transcript.

1. Decode the JSON string fields. Hash each `body` as UTF-8, including the
   last LF. There is no compression, transfer framing or JSON reformatting.
   Recompute the two [Content-Digest fields](https://www.rfc-editor.org/rfc/rfc9530.html#section-2).
2. For each signature, rebuild the component lines in `signature_input` order.
   Use the request values for each component with `;req`. Keep the full target
   URI including repeated parameters in the original order. Sorting pairs
   would collapse the two examples.
3. Append the signature parameters line. Use a single LF between lines and no
   LF at the end. Compare to `signature_base` and `signature_base_sha256`.
   The saved values are intermediate checks. Always reconstruct from the
   candidate request and actual response.
4. Verify the signature over those bytes using the independently pinned
   example key `bFUsgG7GK0u9oTzt4A/awtPVXQeKHBzRtf3LB4dvE0s=`.
   Change only the target to B and compare. Reformatting the response as
   `{"ok": true}` plus LF should fail both signatures.

The response-only signature verifies for either candidate because it says
nothing about the request. Hold when the request is outside the signed scope.
The second signature covers method, target, accept headers, content type and
content digest in addition to the response. This demonstrates one narrow
profile with single-valued headers. Its parser handles just this fixture.
Real services must also cover other inputs that affect their decisions and
pin the expected issuer, audience, request and key history locally. Keep signed
material private if it contains sensitive fields. A digest can reveal guesses
for a short input.

## Offline checks

Run `node verify.mjs` with Node 20+ to check the saved bytes independently
with Node's built-in crypto. In Python 3.10+ with `cryptography` 41+ installed,
use `python3 compare.py`, `python3 make.py` and `python3 -m unittest -q`.
The generator checks the saved bytes by default. All checks are offline.
The tests vary six request fields and five response fields. Across 2,048
synthetic combinations, the response checks hold for 64 and the full match
holds for one. These counts describe test coverage only.

If comparing implementations, the useful result is which candidate matched,
whether the target bytes survived handoff, and the first differing component.
Use only these examples. No private requests, live receipts or payments are needed.
