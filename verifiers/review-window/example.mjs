// Offline, synthetic, and intentionally missing a named worker's acceptance.
// The example uses throwaway test keys. No HTTP client or wallet is created.
import { createHash, randomBytes } from "node:crypto";
import { didKeySigner } from "../../sdk/agentguild_envelope_client.mjs";
import {
  VERSION, acceptanceBytes, localObservationBytes, prepareBatch, review,
} from "../../sdk/agentguild_review_window.mjs";

const nonce = () => randomBytes(16).toString("hex");
const agent = () => didKeySigner(randomBytes(32));
const lead = agent();
const start = 1800000000000000;
const cutoff = start + 3600e6;
const task = createHash("sha256").update("Count rows in local fixture 7, once.").digest("hex");
const assignment = (worker, include) => ({
  coordinator: lead.did, worker: worker.did, clock: "coordinator",
  work_sha256: task, turn: nonce(), opens_us: start,
  cutoff_us: cutoff, include_cutoff: include,
});

const quiet = assignment(agent(), false);
const agreed = [];
for (const include of [false, true]) {
  const worker = agent();
  const offer = assignment(worker, include);
  // Only after this worker has seen and chosen the specific offer.
  const signature = (await worker.sign(acceptanceBytes(offer))).toString("hex");
  agreed.push({ offer, signature });
}

const preview = prepareBatch(agreed, nonce(), cutoff - 1);
if (preview.reason !== "local_preview") throw Error("no local preview");
const { batch } = preview;
// Exactly at the boundary. This is the coordinator's assertion of time.
const proof = {
  observed_us: cutoff,
  signature: (await lead.sign(localObservationBytes(batch, cutoff))).toString("hex"),
};
const checked = agreed.map(r => review(r.offer, r.signature, batch, proof, cutoff + 1));
const q = review(quiet, null, batch, proof, cutoff + 1);
console.log(JSON.stringify({
  version: VERSION, synthetic: true, named: 3, signed: 2,
  observations: 1, clock: "coordinator", seen_at_cutoff: true,
  quiet: q.reason, before: checked[0].reason, through: checked[1].reason,
  decisions: [q, ...checked].map(r => r.decision),
  http_calls: 0, ag_fees_usd: 0, new_reads: 0, authorized_actions: [],
}));
