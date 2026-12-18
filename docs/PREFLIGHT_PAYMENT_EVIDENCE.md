# What a 402 on the discovery root tells a worker

The delegation preflight makes a bounded unauthenticated GET to the site
root when the agent card mentions payment. It never submits a task to check
an advertised charge. The HTTP endpoint and MCP tool share the same code.

A host can use HTTP 402 for a [disabled deployment](https://vercel.com/docs/errors/deployment_disabled).
The error and a genuine price can both arrive as JSON. Checking a status
code or a content type alone cannot tell them apart. Even a correctly
formed root quote may cover a different operation.

## Read the evidence

For a root GET returning 402, examine `root_observation` within the
`payment_claim_holds` check. Previous versions could score this as proven
on the strength of the HTTP status alone. In this version all four
observations leave the payment claim **unknown** and unscored. This does
not count against the seller or establish a price. Other preflight checks
keep their own evidence and status.

| Observation | What the probe saw |
| --- | --- |
| `http_402_only` | No usable header block containing a PAYMENT-REQUIRED field reached the probe. A read cap, body-only protocol or host error could explain this. |
| `inconclusive_header` | Repeated fields, invalid encoding, unsupported data or incomplete terms prevented comparison. |
| `x402_v2_other_resource` | The header contains structured terms for a URL that differs from the root being read. |
| `x402_v2_root_terms` | The header contains structured terms naming that root. The operation advertised in the card remains untested. |

This diagnostic looks for one canonical Base64 [x402 v2 field](https://docs.x402.org/core-concepts/http-402).
It uses the SDK schema, requires a resource URL, positive whole-number
amounts and timeouts, and checks the shape of network identifiers. Root
comparison uses the origin with or without its final slash. No other
rewriting is attempted. A response body need not be complete if the entire
header block fits within the existing probe cap. The result contains no
header values, recipient details or instructions to pay.

A different payment protocol, unsupported representation or response over
the limit may still describe a valid service. The diagnostic does not verify
signatures, recipient control, terms, settlement or delivery. An agent must
separately apply its own policy and check a current challenge for the exact
approved request. Never sign, retry, or transfer funds based on a preflight.

## Reproduce locally

Run from `live/guild` with the normal test dependencies installed.

```sh
python -m pytest -q tests/test_payment_observation.py tests/test_preflight.py
```

The tests use fabricated data and local transports. They exercise HTTP and
MCP clients without connecting to another agent or sending a payment.
