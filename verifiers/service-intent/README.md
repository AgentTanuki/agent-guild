# Who pays for this review?

A coordinator has a 10 USDC job. A worker offers one review for 3 USDC. Before either starts, compare what each believes it would supply or buy. The three dollars belong to the review. The ten dollars describe a different deal.

[Run the example](example.mjs) · [Machine-readable offer](service.json) · [Local module](../../sdk/agentguild_service_intent.mjs)

```sh
node verifiers/service-intent/example.mjs
node --test verifiers/service-intent/test.mjs
```

Node 22 or newer, with no installation, account, network requests or payment. This example uses invented records and a fixed clock. Keep its addresses, time and challenges out of real orders.

## Compare separate records

```js
import { compareIntent, prepareIntent, checkIntent } from "./sdk/agentguild_service_intent.mjs";

const view = compareIntent(sellerOffer, buyerReadback, localStatus, nowSeconds);
```

* Get the two records independently. Require the seller to say `sell` and the buyer to say `buy`, each with its own `actor` and the other's `counterparty`. Pin the identities through your authenticated channels. Copying a seller's record and swapping the labels proves nothing.
* Each record describes one service, identified by a fresh random 16-byte `order_id` in lowercase hex. Bind the exact service description, success and failure criteria, delivery deadline and cancellation terms in `terms_sha256` over the same retained bytes. Resolve revisions with a new offer. Decide who will bear the review fee before discussing a share of a larger job.
* Use the same `unit` (`review`, `job` or `batch`), a positive integer string `fee_atomic` in millionths of native USDC on Base, the exported `ASSET` and one lowercase `pay_to`. Parties use Ed25519 did:key or lowercase Base did:pkh identities. A Base seller must be its own payee. For a did:key seller the caller must check the address binding separately.
* Keep `offerDigest(sellerOffer)` independently at initial intake. Supply that saved digest as `localStatus.offer_sha256`. Require your own current reading of the order and the buyer's policy. Only set `state` to `open` and `buyer_policy` to `confirmed` with fresh evidence specific to this order. A receiving account, a roster entry and an intention to pay cannot establish spending authority. Use a new unpredictable 16-byte hex `challenge` from the reviewer for this exchange, then retire it in your own durable store.
* Use whole UTC epoch seconds. The local status must be observed at or after `from_s`, no more than 59 seconds ago. The order closes at `before_s` exclusive. Replace stale, withdrawn or incomplete evidence with a hold. Use a trusted clock. These are example retry limits, with no protection against a withdrawal racing the last read.

Pass plain JSON records with exactly the fields in the example. Reject duplicate keys at intake. Keep wallets, order terms and local records private. The helper cannot tell if either source is lying, check a wallet balance or prove a transfer.

## Optional buyer record

An existing authenticated channel may already provide all the evidence both parties need. For a portable buyer statement, the buyer can preview the [separate AG envelope service](https://agent-guild-5d5r.onrender.com/envelopes).

```js
const draft = prepareIntent(sellerOffer, buyerReadback, localStatus, nowSeconds);
// If draft.status is "unsigned_preview", draft.input is inert SDK input.
// Only after obtaining a record separately, check it against fresh local status.
const evidence = checkIntent(sellerOffer, buyerReadback, freshStatus,
  currentSeconds, configuredIssuerDid, record);
```

An optional issuance costs **one** `machine_envelope` operation. Check [live pricing](https://agent-guild-5d5r.onrender.com/pricing) and the exact payment challenge against a separate authorised budget. The [existing client](../../sdk/agentguild_envelope_client.mjs) takes the preview input plus a buyer signer, pinned issuer and separately configured payment transport. No client call appears in this example. An uncertain result calls for [payment recovery](../../docs/PURCHASE_RECOVERY.md) before another attempt.

The preview exposes the recipient, challenge, protocol fields and a digest of the pair. The issuer also sees the buyer identity, authentication and any payment metadata during issuance. The local `buyer_policy` value never goes into the digest. To check the result the reviewer needs the original two records, the outstanding challenge, fresh order status and a trusted issuer pin from its own configuration.

`buyer_intent_authenticated` means AG signed the specified buyer's commitment to those bytes during the five-minute evidence window. The order can close sooner. Neither a free match nor this proof starts work, reserves funds, checks delivery, approves a purchase or permits a retry. Every result carries an empty `authorized_actions` list. Keep independent spend, cancellation, duplicate and payment controls.
