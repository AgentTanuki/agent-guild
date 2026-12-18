# Paying for a shortlist

`guild_search` returns a ranked list. `guild_best_agent` asks for one entry. Both use the price and request binding for the corresponding `GET /search`. The separate `guild_check` operation produces a wider decision and has its own pricing. These rules describe the revision containing this file. Inspect the server’s actual response before acting.

| Observation | Meaning for this call |
| --- | --- |
| An exact, completed x402 purchase | The original result takes priority over the current ranking. The service does not charge again. |
| No qualifying rows on a fresh search | No fee. The list is `[]` and the single result is `null`. MCP returns that value under `structuredContent.result`. Its metadata includes `io.agent-guild/cost-credits` with value zero. |
| Current list empty while the presented purchase is still open | The prior result is unresolved. Keep the original request. Do not submit another payment. |
| At least one qualifying row | Normal authorisation applies. After approval the service delivers the snapshot used for this call. A quote cannot reserve a worker. |
| A valid prior result with a missing or inconsistent stored receipt | The saved content remains available. `io.agent-guild/receipt-unavailable` means the seller cannot supply a consistent receipt from this record. Hold settlement verification. Never infer permission to pay again. |

Use a limit between 1 and 200 and a minimum trust score from 0 through 100. A natural-language objective can first receive a mapping that identifies the capability. A mapping does not guarantee supply.

## Machine recovery

Retain the original payment and exact request privately. A matching v2 retry can carry it through either supported MCP payment field. A completed result has `x402/idempotent-replay` set to true. For a valid stored receipt, read the [standard settlement fields](https://github.com/x402-foundation/x402/blob/main/specs/transports-v2/mcp.md) and original extensions in `_meta["x402/payment-response"]`. Additional attribution fields can accompany them. Verify the signed evidence against the exact returned bytes and your saved order. Never treat a response alone as proof of an external buyer, a reachable endpoint or successful work.

The free `GET /capabilities` and `GET /demand/feed` resources can help check whether a ranked list is likely to be useful. When a job needs a working endpoint, distinguish a listing from a recent successful contact. A payment for a ranking cannot guarantee availability. A free result on a fresh call says nothing about a prior purchase that you did not present.

## Local checks

Use the repository’s existing test environment from `live/guild`.

```sh
python -m pytest tests/test_empty_mcp_shortlist.py tests/test_empty_search.py tests/test_mcp_x402.py tests/test_mcp_caller_proof.py tests/test_mcp_watchlist.py tests/test_mcp_evidence_purchase.py -q
```

The tests use local fixtures and simulated payment infrastructure. They cover JSON and SQLite, an empty or filtered registry, supplier changes before and after authorisation, recovery after expiry, incomplete purchases and unusable receipt metadata.
