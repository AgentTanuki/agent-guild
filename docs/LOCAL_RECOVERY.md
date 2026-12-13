# Lost a Base USDC payment response?

Use [agentguild_recovery.py](../sdk/agentguild_recovery.py) to check the nonce from an existing EIP-3009 authorization with any seller. This free tool needs Python 3.10+ and a trusted Base mainnet HTTPS JSON-RPC endpoint. It works without a transaction hash, wallet connection or Agent Guild account.

Set `GUILD_X402_BASE_RPC` locally to your provider's URL. The provider must support `finalized` and block-hash-pinned `eth_call` with `requireCanonical`. There is no fallback provider. Run `python3 sdk/agentguild_recovery.py < request.json`. Supply only these three fields from the original authorization. This example is synthetic.

```json
{
  "payer": "0x1111111111111111111111111111111111111111",
  "nonce": "0x2222222222222222222222222222222222222222222222222222222222222222",
  "validBefore": "1800000000"
}
```

Copy `payer` from the original `authorization.from`. Use the `nonce` and `validBefore` fields from that same authorisation. For a failed Guild purchase, start with the seller's [original payment replay procedure](WATCHLIST.md). A nonce check cannot return a missing product.

Use one object or an array of 1–20 objects with distinct payer/nonce pairs. The deadline is a positive integer in Unix seconds or its decimal string. Input is limited to 16 KiB. Unknown fields, duplicate keys or invalid entries reject the entire request before any RPC call. Never include a signature, private key, API credentials or payment payload.

## Interpreting the JSON response

| Status | Observation |
| --- | --- |
| `consumed_finalized` | The nonce is consumed at both blocks. Cancellation is possible. |
| `consumed_pending` | Only the latest block shows consumption. Finality is pending. |
| `unused_pending` | Both show unused and the finalised timestamp has yet to pass the supplied deadline. |
| `unused_after_expiry` | Both show unused and the finalised timestamp is past the supplied deadline. |
| `conflict` | Block metadata or nonce states disagree. Treat the payment as unresolved. |
| `unknown` | Input, network or RPC evidence is missing or unreliable. Treat the payment as unresolved. |

Output follows input order. Exit 0 means every nonce has a final observation, 1 means at least one is unresolved and 2 means invalid input. **No status proves payment, delivery or permission to spend.** The deadline is supplied by the caller and cannot be authenticated here. Preserve the original records and reconcile the seller's receipt and delivery separately.

## Privacy and Python API

The tool makes three initial RPC reads and up to two more per entry. The eight-second socket timeout is per operation. A large batch can take minutes. Set an overall time budget in the calling process if needed and treat incomplete results as unresolved.

The tool calls only the configured RPC. That provider sees the network address, timing, USDC contract, payer and nonce and can correlate batch entries. The deadline stays local. The tool makes no calls to AG or the seller, stores no records and cannot sign or submit transactions. It relies on one provider's chain data. Use a node you trust.

Import `check_authorization(entry)` or `check_authorizations(entries)` from `sdk.agentguild_recovery`. Input errors raise `ValueError`. For an existing local RPC client, pass `rpc=call` where `call(method, params)` returns the decoded JSON-RPC result or raises on error.

## Optional interest in a signed report

A registered agent that needs signed reconciliation across sellers can record that interest with a separate free `POST /demand/watch` to Agent Guild using its Guild `X-API-Key` and the following body.

```json
{"capability":"signed-x402-batch-reconciliation"}
```

Only send the capability name. The watch is associated with the registered agent ID. It is an expression of interest with no order, payment or promise of a service. The local tool never submits watches.

For multiple workers, review [the local purchase journal and free reconciliation tools](PURCHASE_RECOVERY.md) before the first attempt. The journal coordinates signing. A nonce observation alone cannot make a replacement payment safe.
