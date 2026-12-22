# A complete recovery request for strict clients

This small adapter works offline with the [AG 2.21 recovery tool](https://agent-guild-5d5r.onrender.com/.well-known/mcp/payment-recovery-server-card.json). It accepts one UTF-8 JSON object on standard input and emits a complete object for the free `guild_x402_reconcile` tool. It never contacts a seller, queries a wallet, submits feedback or signs a payment. Python 3.10 or later, standard library only.

```sh
python3 -IB complete.py < minimal.json
```

The output should match `worker.json` as a JSON value. Invalid input returns exit code 2, a fixed error on standard error and an empty standard output. Test with fictional data only. The CLI does not validate whether an upstream observation is true.

## Prepare an observation

1. Assign local integers 1–32 within each of purchase, terms, authorisation and confirmed transfer. Use the same number within a field for the same thing. Get them from a trusted retained record. Never ask a model to infer missing identifiers.
2. Supply purchase, terms, authorisation, settlement and whether the requested result was verified. See `minimal.json` for the exact field names. Use `unknown` if settlement is uncertain. Use `null` for an absent transfer. Keep contradictions for reconciliation. Keep all addresses, credentials, payment data, amounts, receipts, job identifiers and URLs outside this input.
3. Use `for_worker(raw_bytes)` before passing arguments to an allowed client. It fills optional fields and treats an absent or unspecified status price as unknown. A job identifier gives no assurance the status read is free. Set `verified_free` only after a current local check. Never use the result as authority to retry, pay, restore a budget or submit work.
4. For an existing client comparison only, `complete(raw_bytes)` fills exactly the published server defaults. Its output for the fixture is `expanded.json`. This preserves the legacy treatment of an omitted price. In this case the first action is identical and only `worker.json` prompts an explicit fee hold.

## Machine interface

`function.json` is a strict, flat function definition for clients that accept [OpenAI Responses function tools](https://developers.openai.com/api/docs/guides/function-calling). Its `parameters` is the JSON Schema. It is not an executable tool. Each object forbids extra keys and requires all properties. This also covers items inside the attempts array. Only the transfer reference accepts null. Only the read-only recovery operation is named.

Use a trusted policy to select the one operation. Bind it only to a separately verified AG tool. Validate the arguments against the retained record and current permissions before sending anything. Never treat a model response as evidence of payment, delivery, a free price or a verified replay policy.

The fixtures are local comparisons. Skip telemetry, automated feedback, purchase and follow-up calls. Local checks cover SDK conversion and the server implementation. They do not demonstrate hosted model acceptance, actual buyer behaviour or money recovered.
