// Local integration using the existing Guild policy, an ephemeral test issuer
// and two in-memory responses. No wallet, signatures on payments, or network.
import { createHash, randomBytes } from "node:crypto";
import assert from "node:assert/strict";
import { test } from "node:test";
import bs58 from "bs58";
import { canon } from "../../sdk/agentguild_verify.mjs";
import { didKeySigner } from "../../sdk/agentguild_envelope_client.mjs";
import { createAgentGuildX402PaymentPolicy } from "../../sdk/integrations/x402_payment_policy.mjs";
import { createApprovedGetHook } from "../../sdk/agentguild_approved_get.mjs";
import { at, approval, makeRequest, context } from "./fixture.mjs";

const issuer = didKeySigner(randomBytes(32));
const digest = object => createHash("sha256").update(canon(object)).digest();

async function mockDecision(payment) {
  const start = new Date(at - 1000).toISOString();
  const vc = {
    "@context": ["https://www.w3.org/ns/credentials/v2"],
    type: ["VerifiableCredential", "AgentGuildPaymentDecision"],
    id: "urn:example:test-only",
    issuer: issuer.did, validFrom: start, validUntil: new Date(at + 5000).toISOString(),
    credentialSubject: {
      id: "did:example:test", contract: "AGPD-1/1.0", decision: "allow", payment,
      policy: { effective: { max_risk: 30, min_confidence: 0.75 } },
    },
  };
  const options = {
    "@context": vc["@context"], type: "DataIntegrityProof", cryptosuite: "eddsa-jcs-2022",
    created: start, verificationMethod: issuer.did + "#" + issuer.did.slice(8),
    proofPurpose: "assertionMethod",
  };
  const signature = await issuer.sign(Buffer.concat([digest(options), digest(vc)]));
  return { ...vc, proof: { ...options, proofValue: "z" + bs58.encode(signature) } };
}

for (const scenario of ["match", "substitution", "modified proof subject", "revoked during review"]) {
  test("existing AG policy, fully offline: " + scenario, async () => {
    let requests = 0;
    const local = approval();
    const policy = createAgentGuildX402PaymentPolicy({
      host: "https://guild.example",
      fetchImpl: async () => Response.json({ did: issuer.did }),
      meteredFetch: async (_url, opts) => {
        requests++;
        assert.doesNotMatch(opts.body, /job-a|provider-a/);
        const { payment } = JSON.parse(opts.body);
        const result = await mockDecision(payment);
        if (scenario === "modified proof subject") result.credentialSubject.payment.amount = "10100";
        if (scenario === "revoked during review") local.state = "revoked";
        return Response.json(result);
      },
      now: () => new Date(at),
    });
    const hook = createApprovedGetHook({
      request: makeRequest(scenario === "substitution" ? "job-b" : "job-a"),
      readApproval: () => local, policy, now: () => at,
    });
    const outcome = await hook(context());
    assert.equal(requests, scenario === "substitution" ? 0 : 1);
    if (scenario === "match") assert.equal(outcome, undefined);
    else assert.equal(outcome.abort, true);
  });
}
