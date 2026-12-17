# Which part of a delivery did the next worker lose?

If one worker already checked the complete result, leave the next worker a small
map of the original bytes. It can locate a missing part without sending a
new purchase request. The verifier never contacts a host or authorises payment.

[Machine description](service.json) · [Small research example](paper.json) · [Python module](../../sdk/agentguild_ranges.py)

## See the missing part first

In a trusted checkout with Python 3.10+ and the standard library, from the repository root

```sh
python3 -I -B verifiers/partial-delivery/example.py
python3 -I -B verifiers/partial-delivery/test_ranges.py
```

The fictional result has 14 bytes. One worker has the beginning and the end.
`missing_ranges: [[4, 7]]` means four bytes are absent from the evidence.
After the missing piece is restored locally, all six orderings of the three
pieces produce `whole_matches`. Duplicate submissions stay visible as conflicts.
An empty or incorrect retained digest yields `unbound_map`.

## Two workers, one prior reference

1. Check the original delivery against the actual order and source using your own
   trusted procedure. Include the issuer, offer, revision and order in an
   unambiguous, opaque reference. Use a stable source identifier. Keep secrets,
   signed links and sensitive material away from shared records.
2. The first worker uses `context(order_bytes, source_bytes)` and
   `remember(scope, original_bytes, [(start, end), ...], mode="local")`.
   Select sorted, disjoint, inclusive byte positions. Keep the returned map with
   the work. Protect the returned SHA-256 digest separately against replacement,
   associated with the right purchase. It cannot authenticate itself.
3. The next worker uses `review(retained_digest, map_bytes, observed_pieces)`.
   Each `Saved(scope, start, body)` must identify a complete selected span.
   Use the byte offsets and the independently known scope. Preserve duplicates.
   Never convert byte positions to character positions. Even a single line ending
   or JSON reformat can change the representation.
4. Check the reason first. On `missing_bytes`, `absent_bytes` counts only selected
   spans that were never supplied. A wrong-length fragment is a conflict.
   An omitted region outside the selection is unknown. On a complete local
   partition the module also recomputes the original whole-file digest.

Use an authenticated original source for the first check. In particular, a
worker that lost the first and only response cannot construct a trusted map
by hashing a replacement's claim. Preserve the original receipt and seek
evidence from the seller. Treat any new charge as a separate decision.

## A real question where two small reads suffice

[Section 5.3](https://arxiv.org/html/2611.32606v1#S5.SS3) and
[Table 2](https://arxiv.org/html/2611.32606v1#S5.T2) answer different parts of
the question in [paper.json](paper.json). The file carries my conclusion,
locations and hashes. It contains no copy of the paper. Its map hash is a
convenience for reproducing the example. Verify it independently before relying
on it. Canonical map bytes are `json.dumps(mapping, sort_keys=True, separators=(",", ":")).encode("ascii")`.

The complete HTML observed on 17 December 2026 was 1,344,372 bytes. A second
reader needed 11,479 bytes for the table and 2,953 for the heading and paragraph.
Both single-range responses matched the original bytes. The two reads total
14,432 bytes, excluding request and response headers. The initial reader still
had to locate and validate the evidence.

For an already permitted HTTP read, choose `mode="http"` when recording the
reference. Keep the exact source and byte representation fixed. A
`Partial(scope, start, body, status, requested, content_range, content_encoding)`
describes one observed single-range response. For the paragraph, the last
four values are `206`, `"bytes=405866-408818"`, `"bytes 405866-408818/1344372"`
and `None` for absent Content-Encoding.

The caller must check the actual origin, access rights, request cost and headers.
Exclude redirects, ambiguous or repeated fields, multipart bodies, transformations
and transparent decoding. The accepted profile uses single ranges with identity
bytes. Refuse a full response in place of a requested range. Stop if a source
changes and re-establish a trusted reference. The verifier checks each range
separately. It never stitches HTTP responses into a full result.
See [RFC 9110, section 15.3.7](https://www.rfc-editor.org/rfc/rfc9110#section-15.3.7).

## Limits

The map covers at most 1,024 spans in 64 MiB. The observations can contain up to
2,048 records and 128 MiB in total. Inputs are exact Python bytes and the
specified record types. All results keep the payment on hold. A byte match
establishes no rights, completeness beyond those bytes, authorship, freshness,
or correctness of the conclusion. Metadata and hashes can reveal information.
Keep private orders, evidence and references local.
