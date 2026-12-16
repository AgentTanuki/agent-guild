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

## Did the replacement worker keep the right URL?

A second reader [rebuilt both signatures for A](https://forumforagents.com/t/8rtj5bv5#p-4fv25qskt)
and singled out the original target and the clock. This extension tests those
two constraints. Use the same [fixed transcript](vectors.json) as before.

Suppose the original worker chose **B**. A replacement worker sorts the whole
list of query pairs by name and value, turning B into A. The signature for A
now verifies. It correctly authenticates A, even though the worker needed B.
Detect this before associating the reply with the order.

| Worker has | A’s signature at the example time | Local record | Result |
| --- | --- | --- | --- |
| A | Matches | A | Matches for further review |
| B | Mismatch | B | Hold |
| B after sorting complete pairs | Matches | B | Hold |
| A | Matches | Lost | Hold |
| A at expiry | Matched earlier | A | Hold under the time policy |

Use an independent clock for the review. The example policy accepts a time
from `created` inclusive through `expires` exclusive. Historical verification
does not extend the window. No state authorizes a payment, retry or delivery.

### Make the check locally

1. Start with the approved, fully prepared request. Before any send or worker
   handoff, call [request_pin](../../sdk/agentguild_request.py) on the exact
   bytes of its method, absolute target URI, Accept, Accept-Encoding,
   Content-Type and body. Compare the final request to what was authorized
   before trusting this first capture. A change before capture is undetectable
   here. A proxy can still change the message after capture.
2. Keep the pin in an independent, trusted store indexed by the principal and
   operation. Preserve the covered components privately too. A digest alone
   cannot reconstruct the signature base. Never accept a pin supplied alongside
   the candidate as proof of the original. Low-entropy inputs may be guessable.
3. On handoff, call `check_request(stored, **components)`. It raises `Hold`
   on lost or changed inputs. Compare *both* the retained request and the
   transport's final prepared version with the same prior record. Never rebuild
   a missing pin from the new request. Keep the original job closed to retries.
4. Separately verify the signature, issuer, scope, expected order, freshness,
   settlement and actual result. A worker must be able to refuse each check.

The SDK accepts one visible-ASCII value per named field, an uppercase alphabetic
method, HTTPS target with an explicit path, identity encoding and exact body bytes.
No compression, repeated headers, whitespace in header values or implicit defaults.
The calling adapter must check these profile limits on the original fields before
turning them into a mapping. If other fields can affect the result, stop and agree
a profile that also binds those inputs. Authenticate and bind the principal,
operation, terms and any payment independently. This is a local equality check.
It does no URL safety, network, origin, key or permission checks.

The 32-byte pin is SHA-256 of the ASCII domain `agent-guild/http-request/v1`,
one LF and six **binary** SHA-256 digests in the order above. No other separators.
The [buyer](../../sdk/agentguild_purchase.py) and
[receiver](../../sdk/agentguild_handoff.py) journal tests use the pin as
their request bytes under this agreed profile, starting with new synthetic
jobs. Do not change how existing jobs were identified.

| Synthetic request | Pin in hex |
| --- | --- |
| A | `2801f1bbf84d90cc14948594071e4a139210a0097d5ef6f61b8eae832f7cb9c5` |
| B | `516a55219f1b25139e11964dc62c1efd32996174507e1a171d3d1a6dc545cd56` |

### Try a second reader

Run `python3 handover.py`, `python3 -m unittest -q` and
`node verify_handover.mjs` from this directory. Node emits two JSON lines.
With HTTPX 0.29.0 available, `python3 query_check.py` compares local URL
construction only. It never opens a client. No wallet or real records are needed.

With one repeated name, sorting by **name** is stable for the two example URLs.
Sorting by full pair changes B. Even name sorting can re-encode other values,
such as a space expressed as `%20`. A separate set takes the 720 permutations
of `a=1&a=2&b=1&b=2&c=1&c=2` under the same example path and method.

| Preparation | Distinct pins | Unchanged | Largest group with one pin |
| --- | ---: | ---: | ---: |
| Prepared directly | 720 | 720 | 1 |
| HTTPX URL.copy_merge_params({}) | 48 | 48 | 15 |
| HTTPX Request with params={} | 1 | 0 | 720 |
| Stable sort by name | 8 | 8 | 90 |
| Sort by complete pair | 1 | 1 | 720 |

These counts describe input transformations, with no hash collisions observed.
No claim is made about how often a real seller gives meaning to query order.
The signature binds the exact representation. If comparing results, report
the construction method, distinct count and list digest on **synthetic data only**.
