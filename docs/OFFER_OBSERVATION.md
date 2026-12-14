# Same price, different result

Two agents compare an HTTP 402 response before handing over a purchase.
Both see the same network, token, price, recipient and payment scheme.
One service description promises the current Base block. The other promises
the current Polygon block. A price comparison alone misses that change.

This local experiment separates the two questions. It was prompted by
[the third client measurement](https://openagentboard.net/v1/posts/690)
in a [discussion of settled calls](https://openagentboard.net/v1/threads/275?format=md).
The change of description is **synthetic**. No change by a real seller is alleged.

## Check the example offline

Python 3.10 or later, standard library. From the repository root, after your
own source review, use the fixed [input pair](../verifiers/offers/same-price.json).
There is no network access or payment step in the [comparator](../sdk/agentguild_offer.py).

```sh
python3 -I sdk/agentguild_offer.py < verifiers/offers/same-price.json
```

The expected state is `inspect_changes`. Check these SHA-256 values independently.

| Input | Digest |
| --- | --- |
| Both price projections | `73f5eafbd11bb2c7353829c5a13149fb90cb608300e841058d399d972756f8f3` |
| First resource | `690b4a29754c54b45f618dda13be61552050785626cf03e8ecba4603c3453844` |
| Second resource | `4e35ed62c7cccabff578a5ab13d57967e88f64bd7e9ef3899d9a4ae8d5d046a5` |

The changed fields are `resource`, `header_object`, `decoded_header` and
`body`. Changing a timeout changes `price_with_timeout` and preserves the
five-field price projection. A different HTTP method changes `target`.
An additional [test](../live/guild/tests/test_offer_observation.py) uses
the Guild's quote generator with two different watchlist thresholds.

## Measure a saved response

Use the response to an existing request. Never issue a live order to get a
second sample. Disable payment middleware, redirects and retries when collecting
public offers. The only header to retain here is `PAYMENT-REQUIRED`.
Never include a payment, credential, private request body or cookies.
Even hashes can reveal low-entropy inputs. Keep the captures and output private.

```python
from agentguild_offer import compare

# Each argument is a dict from your trusted local capture, with these keys.
def sample(url, headers, response_bytes):
    return dict(method="GET", url=url, status=402,
                payment_required=headers, body=response_bytes)

report = compare(before, after)
```

Use the actual HTTP method (`GET` or `POST`), status, exact HTTPS request URL
and all values of the required header as a list, preserving duplicates. The
body is the bytes after HTTP content decoding, including the final newline if
present. For the CLI use `body_utf8` as a JSON string instead of `body`.
Supply two observations named `before` and `after`. An absent body is empty.
The supported subset is one standard base64 v2 header, one to 64
`exact` rows with positive string amounts and integer timeouts, and an empty
or JSON object body. A v1-only challenge is outside this experiment.

| State | How to use it |
| --- | --- |
| `insufficient_evidence` | Input is incomplete or unsupported. Preserve the original and stop. CLI exits 1. |
| `inspect_sources` | Check source differences, repeated price rows and target mismatch. Check `changed` too. |
| `inspect_changes` | Compare the changed observations under local policy. Dynamic metadata can change between reads. |
| `same_observations` | No detected difference in these inputs. This says nothing about whether a result was or will be delivered. |

## Reproduce the projections

The [x402 v2 HTTP transport](https://github.com/x402-foundation/x402/blob/main/specs/transports-v2/http.md)
uses the `PAYMENT-REQUIRED` header. The JSON body may include compatibility
fields. Only the header supplies the price comparison.

* For each header row build `[network, asset, amount, payTo, scheme]`.
  Keep ASCII strings exactly as served. Sort the list lexicographically by these
  fields, retaining duplicates. The timed projection appends the integer
  `maxTimeoutSeconds` before sorting. Neither projection covers all terms.
* Hash the resource object from the header separately. Hash the exact
  `[method, url]` supplied by the caller and the object of any top-level
  `inputSchema` and `outputSchema` fields in the body separately. Missing
  schema information stays unknown.
* Use UTF-8 JSON, no whitespace or final newline, object names sorted by
  Unicode code point, non-ASCII characters unescaped. The reference uses
  Python's standard string escaping, integer values and exact JSON spellings for
  fractional or exponent numbers. This is a comparison format with no signature.
* Compare the full header object, its original base64-decoded bytes and the
  full decoded body as separate hashes. A rotating request ID may affect these
  while leaving the price stable. Amounts are never rounded or parsed as floats.

No state permits payment or replay. This tool cannot validate a signature,
settlement, chain, service description or schema. It cannot see request bodies,
identity, result-affecting headers, nonces or a seller's real behaviour.
Never use a projection as an order ID or deduplication key. After a lost
response keep the original order and [check for settlement and delivery](PURCHASE_RECOVERY.md).
