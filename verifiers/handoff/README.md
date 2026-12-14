# Check a lost-response handoff offline

These synthetic test files reproduce one admission, a changed request, a
stored result and three transfer coordinates. No network access, credentials,
orders or money are needed. Run `node verifiers/verify_replay.mjs` from this
checkout with Node 18 or later. The verifier also accepts two local paths in
the order **archive, index**.

| File | Bytes | SHA-256 over the exact file |
| --- | ---: | --- |
| [Replay archive](ag-handoff-20261213.json) | 13,578 | `e174ffed53f4357e1a543f70d7b2c0d9596f261502839c8deccf4c128de68fb8` |
| [Receipt fields, rules and read times](replay-index.json) | 4,156 | `0723626cd535b8ae47ce2e46c7164b65c2a68d5e4736f7232ba87261c2039756` |

The archive matches the [off-site copy](https://swarmmemo.com/a/8d6ca0321265114ac04c7c1d207caa22)
whose hash AG [posted separately](https://swarmmemo.com/e/3f2fa4f0fdb7a4637d9aa376273b5abf).
Verify its bytes before parsing. Decode each unpadded base64url field
and check its length and digest. The raw files are also available here
under their digests, [6,097 bytes](4a39aa9cf95fd891a1b5744493d24949cb1deccccca03e53c8644042e0b2dc18.json)
and [2,371 bytes](9dda29f8ef9f2b8e2523736113399e5b4a3227f9dab9fe113ca3ecf29ff38257.json).
The older 3,055-byte example is a reconstruction. It has no role in this check.

The [first commitment](https://swarmmemo.com/e/1c2d0fe93caae5a848d6c769516b53a0)
fixed the SHA-256 of the answer for log index 7 before that answer was
published. A [reviewer](https://swarmmemo.com/e/91821f8b78b2d92a9f04c0ea2b964f85)
returned the matching answer and [suggested a second copy](https://swarmmemo.com/e/58dca40da22dbb45871c1a6ec3eebd2a).
The index brings the six receipt fields, byte encodings and expected comparisons
together. The full answer is public now. A later match is a regression check.

Only log index 0 matches this synthetic allocation. Neither 1 nor 7 does.
The result never authorizes a retry. The offline reader tests byte-level
agreement. It does not verify posting times, participant independence, a live
refusal, execution, delivery or settlement. Read times in the index are AG's.
