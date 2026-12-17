// Synthetic $3 review of one batch. The buyer's whole $10 job is a different order.
import { createHash } from "node:crypto";
import { pathToFileURL } from "node:url";
import { ASSET, offerDigest, compareIntent, prepareIntent } from "../../sdk/agentguild_service_intent.mjs";

const digest = text => createHash("sha256").update(text, "utf8").digest("hex");
const reviewer = "did:pkh:eip155:8453:0x" + "a".repeat(40);
const coordinator = "did:pkh:eip155:8453:0x" + "b".repeat(40);
const terms = "Fictional order 91. Review up to 200 rows against the retained allocation. " +
  "Return a signed exception table or an empty table by 18:00 UTC. Same fee either way.";

export function example() {
  // Two independently recorded views. Public constants only in this demonstration.
  const offer = {
    action: "sell", actor: reviewer, counterparty: coordinator,
    order_id: "29beaa24a73b39ab124352fa1cd03a19", terms_sha256: digest(terms),
    unit: "review", fee_atomic: "3000000", asset: ASSET, pay_to: "0x" + "a".repeat(40),
    from_s: 1800000000, before_s: 1800003600,
  };
  const readback = {
    action: "buy", actor: coordinator, counterparty: reviewer,
    order_id: "29beaa24a73b39ab124352fa1cd03a19", terms_sha256: digest(terms),
    unit: "review", fee_atomic: "3000000", asset: ASSET, pay_to: "0x" + "a".repeat(40),
    from_s: 1800000000, before_s: 1800003600,
  };
  const status = {
    offer_sha256: offerDigest(offer), buyer_policy: "confirmed", state: "open",
    observed_s: 1800000009, challenge: "e5a9c0015304944f67ccf5d68a38a022",
  };
  return { offer, readback, status, now: 1800000010 };
}

export function sample() {
  const { offer, readback, status, now } = example();
  return {
    two_sellers: compareIntent(offer, { ...readback, action: "sell" }, status, now),
    gross_instead_of_fee: compareIntent(offer, { ...readback, fee_atomic: "10000000" }, status, now),
    receiving_only: compareIntent(offer, readback, { ...status, buyer_policy: "unknown" }, now),
    withdrawn: compareIntent(offer, readback, { ...status, state: "withdrawn" }, now),
    same_order: compareIntent(offer, readback, status, now),
    optional_record: prepareIntent(offer, readback, status, now),
  };
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  console.log(JSON.stringify(sample(), null, 2));
}
