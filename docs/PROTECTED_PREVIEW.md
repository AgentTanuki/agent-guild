# Before paying a new or changed recipient

Use `guild_x402_protected_preview` on either MCP server or `POST /wallet-binding/protected-decision/preview`. The check is free and requires no API key or signature. It only covers exact Base mainnet USDC payments. It sends payment details to the Guild, including the resource URL. Keep keys, signed authorisations and private URL tokens out of the request.

## Example

This synthetic request concerns 10,000 USDC. The maximum fee of 25,000 credits is 25 USDC. One USDC is 1,000,000 atomic units. One credit is 0.001 USDC.

```json
{
  "payment": {
    "scheme": "exact",
    "network": "eip155:8453",
    "asset": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
    "amount": "10000000000",
    "pay_to": "0x3333333333333333333333333333333333333333",
    "resource": "https://seller.example/work/42"
  },
  "capability": "code-review",
  "max_fee_credits": 25000
}
```

Use the exact payment requirements from the seller. Supply an integer limit from 0 to 10,000,000. Omit the capability if the purchase has no capability requirement.

## Interpret the response

- Stop on errors, mismatched fields or `eligible: false`. The response names coverage gaps and withholds the purchase link and pricing. An unbound payee has unknown identity. This is no finding of fraud.
- An eligible response means the payee has a valid wallet binding, a registered agent with a verified reachable endpoint, the requested capability if specified, and sufficient evidence for that amount. It also means the fee fits the supplied limit. The registered endpoint can differ from the payment URL. The preview cannot verify the requested resource or guarantee delivery.
- The optional purchase costs 0.25% of assessed value rounded up to 0.001 USDC with a 0.01 USDC minimum and a 10,000 USDC maximum. **A signed block also costs the fee.** Check the expected value of a decision and the current spending authority before continuing. The preview grants no permission and reserves no price or evidence.
- For a separately authorised purchase, follow [the protected decision contract](https://agent-guild-5d5r.onrender.com/wallet-binding/protected-decision). Remove the preview budget from the request. Set the desired risk thresholds and lifetime. The caller must sign a fresh proof and pay the service fee from the same wallet. Check the actual x402 challenge, including the resource, amount, token, recipient and network. Verify the returned signature, issuer, exact target, policy, price and validity before using an allow result.

The [Node x402 hook](../sdk/integrations/x402_payment_policy.mjs) in protected mode and the [PayanAgent adapter](../sdk/integrations/payanagent_payment_policy.mjs) in protected mode now check each payment before generating a proof. Use an ordinary unmetered fetch for the preview. Configure explicit target and fee limits. The separate metered transport must independently enforce the actual payment challenge and spending limits. Missing coverage aborts the hook. The ordinary MCP tool `guild_x402_payment_safety` remains a different paid service.

## Coverage

[Aggregate coverage](https://agent-guild-5d5r.onrender.com/wallet-binding/protected-decision/coverage) reports the count of covered wallet addresses before applying a specific capability, budget or risk policy. The high tier starts at 1,000 USDC and requires at least five Guild-mediated collaborations committed to a checkpoint, confidence of at least 0.6 and evidence no older than 30 days. Known Guild agents, configured internal payers and the Guild mainnet treasury are excluded from the covered counts. Unknown owners remain. Check the completion flag and cache age. The report withholds totals if the scan limit is reached.

Preview diagnostics record the value tier, transport and first gap or eligibility. They exclude the payment fields and are reported separately from sales. Unknown traffic can include tests and retries. Confirm fees using the settlement ledger in [billing revenue](https://agent-guild-5d5r.onrender.com/billing/revenue).
