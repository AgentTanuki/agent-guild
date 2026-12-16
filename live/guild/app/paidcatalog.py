"""ONE canonical description of what Agent Guild sells, rendered onto every
machine-readable discovery surface.

Why this module exists (2026-08-01)
-----------------------------------
The paid layer was live, correctly priced, fail-closed and x402-conformant —
and completely undiscoverable. Verified that day:

  * x402 Bazaar: 0 catalog entries for this host and 0 for each of the three
    operation names (CDP `/discovery/search`, queried directly).
  * The ONLY documented route into that catalog is a SETTLED payment through
    the CDP facilitator whose payload echoes the `bazaar` extension. There is
    no registration, publication or submission API — confirmed by omission
    across the x402 v2 spec, the bazaar extension spec and CDP's facilitator
    API reference, which exposes exactly two write endpoints (verify, settle).
  * That makes Bazaar listing UNREACHABLE while revenue is $0: it requires a
    paying counterparty, which is the very thing discovery is supposed to
    produce. Catalog presence is downstream of a first sale, not upstream.

So the next-strongest AUTOMATED machine-to-machine discovery surfaces are the
ones we already serve and that machines already read: the A2A agent card, MCP
tool descriptions, the well-known manifest, llms.txt and registry metadata.
They were all silent about the paid layer. An agent could not learn that a
deep preflight exists, what it costs, or what it returns, without first
tripping a 402 on a route it had no reason to call.

Design rules
------------
1. ONE source of truth. Prices come from `pricing`, never re-typed, so a
   surface can never advertise a price the gateway will not honour.
2. Every surface names the FREE alternative next to the paid one. An agent that
   should not pay must be able to see that from the offer itself.
3. Every surface has a STABLE SOURCE ID (`SOURCE_IDS`). Impressions are
   recorded per (operation, source) so "which surface produces qualified paid
   attention" is a measured question, not an opinion.
4. Nothing here invents an x402 field. The 402 challenge is built by
   `payments`/`x402` against the official v2 schema; this module is our OWN
   documentation surface and is deliberately separate from it.
"""
from __future__ import annotations

from typing import Any, Optional

from . import pricing

#: Stable identifiers for each machine-readable surface that can carry a paid
#: offer. These are recorded on every impression and MUST NOT be renamed —
#: renaming one silently splits its history in two.
SOURCE_IDS = (
    "paid_offer:agent_card",      # A2A agent card (/.well-known/agent-card.json)
    "paid_offer:mcp_tool",        # MCP tool description / discovery
    "paid_offer:manifest",        # /.well-known/agent-guild.json
    "paid_offer:llms_txt",        # /llms.txt
    "paid_offer:registry",        # MCP Registry publisher metadata
    "paid_offer:clawhub_skill",   # installed ClawHub agent policy skill
    "paid_offer:codex_plugin",    # installed Codex/Claude plugin bundle
    "paid_offer:agent_skills",    # domain-owned Agent Skills policy
    "paid_offer:x402_challenge",  # the 402 itself (a caller already on a route)
)

#: The canonical paid operations, derived from the ACTUAL request
#: builders in `payments` and the ACTUAL public routes in `main`.
#:
#: ENTRYPOINT vs SETTLEMENT RESOURCE — these are NOT the same thing and this
#: module must never conflate them (Codex review, 2026-08-01, which caught an
#: earlier revision of this file advertising three call signatures that a buyer
#: could not execute):
#:
#:   * `entrypoint`  — what a machine actually CALLS. Method, path and where
#:                     the parameters go (query string vs JSON body). This is
#:                     an instruction, so it must be executable verbatim.
#:   * `settlement`  — the CANONICAL RESOURCE the x402 challenge binds and the
#:                     payment settles against, built by `payments.*_request`.
#:                     It is a canonicalised URL (sorted query, defaults
#:                     applied) and for a body-parameterised route it does NOT
#:                     look like the call you make. It is here so a third party
#:                     can match a catalog entry to a challenge — not so anyone
#:                     tries to call it.
#:
#: When they differ, both are published and labelled. When an operation has no
#: directly callable HTTP route at all (watch_cycle), we say exactly that and
#: point the machine at the flow that does exist.
_OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "operation": "fraud_check",
        "buyer_intents": ["check the agent fraud watchlist for possible collusion among Guild IDs",
                          "list agents at or above a minimum collusion suspicion score",
                          "review flagged agents and their collusion suspicion reasons"],
        "entrypoint": {"method": "GET", "path": "/flags",
                       "query_params": {"min_suspicion": 0.4}, "body": None,
                       "key_required": False, "directly_callable": True,
                       "auth": "x402 or X-API-Key for sandbox credits"},
        "what_you_get": "Filtered Guild graph, scores, reasons, clusters and content ID.",
        "why_it_is_worth_it": "Check multiple Guild agent IDs in one read. "
                              "Suspicion is a signal, never a finding of fraud.",
        "free_alternative": "GET /flags/preview for coverage and default content ID.",
    },
    {
        "operation": "signed_watchlist",
        "buyer_intents": ["verify a version of the Guild collusion watchlist offline",
                          "compare reviewer diversity and linked tasks across flagged agents"],
        "entrypoint": {"method": "GET", "path": "/flags/evidence",
                       "query_params": {"version": "<version>"}, "body": None,
                       "key_required": False, "directly_callable": True,
                       "auth": "Get version from free GET /flags/preview first. "
                               "Pay via x402 or use X-API-Key for sandbox credits."},
        "alternatives": {"mcp": "guild_watchlist_preview then guild_watchlist_evidence"},
        "what_you_get": "Signed 24-hour default watchlist, registered DIDs, reviewer counts, "
                        "receipt links by count and evidence dates. Guild graph only.",
        "why_it_is_worth_it": "One portable export for a fleet. Reuse until changed or expired. "
                              "No new charge if the requested version is unavailable.",
        "free_alternative": "GET /flags/preview. Verify free via POST /flags/evidence/verify.",
    },
    {
        "operation": "machine_envelope",
        "buyer_intents": (
            "sign a machine-to-machine message",
            "prove which agent authorized an instruction",
            "create an offline-verifiable receipt for a private payload",
        ),
        "entrypoint": {
            "protocol": "http",
            "method": "POST",
            "path": "/envelopes/issue",
            "query_params": None,
            "body": {
                "kind": "intent",
                "recipient": "did:key:<recipient or other identifier>",
                "payload_sha256": "<64 hex chars: digest of exact message bytes>",
                "nonce": "<caller-unique message id, 8..128 chars>",
                "ttl_seconds": 3600,
            },
            "auth": (
                "no account or API key required — use the same Base EOA for "
                "agent-guild/caller-proof-evm/v1 and x402 payment, or present "
                "the legacy did:key caller-proof/v1"),
            "key_required": False,
            "caller_proof_required": True,
            "directly_callable": True,
            "client": {
                "language": "javascript/typescript (node)",
                "source": "/sdk/agentguild_envelope_client.mjs",
                "factory": (
                    "createEvmMachineEnvelopeClient({evmSigner})"),
                "operation": (
                    "client.issue({payload, kind, recipient, nonce, ...})"),
                "dependencies": ["@x402/fetch", "@x402/evm"],
                "identity": (
                    "The same caller-owned Base EOA signs the exact request "
                    "with EIP-191 and pays x402; no registration or second "
                    "identity key is required."),
                "custody": (
                    "Payload bytes and signer private keys remain under "
                    "caller control and are never uploaded or persisted."),
            },
            "receiver": {
                "language": "javascript/typescript (node)",
                "source": "/sdk/integrations/machine_envelope_receiver.mjs",
                "factory": (
                    "createAgentGuildMachineEnvelopeReceiver({"
                    "expectedIssuers, recipient, replayStore})"),
                "operation": "await gate.authorizeA2AMessage(message)",
                "policy": (
                    "keep discovery free; require, verify and atomically "
                    "consume one exact envelope before consequential work"),
            },
            # The exact settlement binding is an opaque server-derived hash of
            # normalized body + authenticated sender DID. It is deliberately
            # not a caller-supplied body field.
            "server_derived_settlement_params": ["request_sha256"],
        },
        "alternatives": {
            "mcp": ("guild_envelope_issue(kind=..., recipient=..., "
                    "payload_sha256=..., nonce=...)"),
            "verify": "guild_envelope_verify(envelope=<issued envelope>)",
        },
        "what_you_get": (
            "A privacy-preserving, Guild-signed machine communication envelope "
            "binding an authenticated sender DID to an exact payload "
            "digest, recipient, purpose, nonce, expiry and optional economic "
            "terms. The payload itself never reaches the Guild."),
        "why_it_is_worth_it": (
            "It turns ephemeral machine intent into a portable, non-repudiable "
            "record a recipient, arbiter or downstream agent can verify without "
            "trusting either participant. The scope is explicit: integrity and "
            "provenance, never an endorsement that the message is true."),
        "free_alternative": (
            "Create either supported Agent Guild caller proof yourself and "
            "send it directly with the message — free and sender-verifiable, "
            "but without the independent Guild issuance timestamp. Verifying "
            "any Guild envelope at POST /envelopes/verify is always free."),
    },
    {
        "operation": "payment_decision",
        "buyer_intents": (
            "is this wallet safe to pay",
            "authorize an x402 payment before signing",
            "verify an agent payee on Base",
        ),
        "entrypoint": {
            "protocol": "http",
            "method": "POST",
            "path": "/wallet-binding/decision",
            "query_params": None,
            "body": {
                "payment": {
                    "scheme": "exact",
                    "network": "eip155:8453",
                    "asset": "<EVM token contract>",
                    "amount": "<positive atomic-unit integer string>",
                    "pay_to": "<exact counterparty EVM address>",
                    "resource": "<exact http(s) resource URL>",
                },
                "capability": "<optional required capability>",
                "policy": {"max_risk": 32.99, "min_confidence": 0.5},
                "ttl_seconds": 300,
            },
            "auth": "none required — pay per call from the 402 challenge, "
                    "or send X-API-Key to draw on a credit balance",
            "key_required": False,
            "directly_callable": True,
            "client": {
                "language": "javascript/typescript (node)",
                "source": "/sdk/integrations/x402_payment_policy.mjs",
                "factory": "createAgentGuildX402PaymentPolicy({meteredFetch})",
                "operation": "client.onBeforePaymentCreation(policy)",
                "dependencies": ["official x402 client"],
                "recursion_safety": (
                    "meteredFetch must be a separate unguarded x402 client; "
                    "a funded Agent Guild API key may use ordinary fetch"),
                "payanagent_mcp": {
                    "source": "/sdk/integrations/payanagent_payment_policy.mjs",
                    "factory": "createPaymentPolicy(context)",
                    "environment": "PAYANAGENT_PAYMENT_POLICY_MODULE",
                    "default_mode": "protected",
                },
            },
            "server_derived_settlement_params": ["request_sha256"],
            "marketplace_transport": {
                "method": "POST",
                "body": {"request": "<exact payment decision request>",
                         "caller_proof": "<proof over RFC 8785 JCS(request)>"},
                "client": "/sdk/agentguild_envelope_client.mjs",
                "helper": "paymentDecisionMarketplaceInput",
                "discovery_guarantee": (
                    "an empty anonymous probe returns a non-executable quote; "
                    "an unsigned payment retry is rejected before settlement"),
                "relay_binding": (
                    "request.x402_resource_url must be the exact canonical "
                    "Payan buy URL and is sealed by caller proof"),
            },
        },
        "alternatives": {
            "mcp": (
                "guild_x402_payment_safety(payment={scheme, network, asset, "
                "amount, pay_to, resource}, capability=..., policy=...)"),
            "free_identity_only": (
                "GET /wallet-binding/resolve?address=<payee>&network=<CAIP-2>"),
            "verify": "POST /wallet-binding/decision/verify",
        },
        "what_you_get": (
            "A short-lived W3C Verifiable Credential whose eddsa-jcs-2022 "
            "proof binds the exact selected payee, network, asset, atomic "
            "amount and resource to active wallet identity, current risk "
            "evidence, explicit thresholds and an allow/block decision."),
        "why_it_is_worth_it": (
            "It runs at the last reversible moment before a wallet signs. The "
            "buyer keeps a portable record of exactly why that irreversible "
            "payment was allowed or blocked, even if the Guild later goes "
            "offline."),
        "free_alternative": (
            "GET /wallet-binding/resolve is free and returns signed exact-"
            "wallet identity evidence, but no current risk evaluation or "
            "signed transaction-specific decision."),
    },
    {
        "operation": "protected_payment_decision",
        "buyer_intents": (
            "protect a high-value USDC payment",
            "screen a counterparty before a large transfer",
            "bind agent evidence to an exact payment",
        ),
        "entrypoint": {
            "protocol": "http",
            "method": "POST",
            "path": "/wallet-binding/protected-decision",
            "query_params": None,
            "body": {
                "payment": {
                    "scheme": "exact", "network": "eip155:8453",
                    "asset": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
                    "amount": "<positive atomic USDC integer>",
                    "pay_to": "<exact counterparty EVM address>",
                    "resource": "<exact protected payment URL>",
                },
                "capability": "<optional required capability>",
                "policy": {"max_risk": 32.99, "min_confidence": 0.5},
                "ttl_seconds": 300,
            },
            "auth": (
                "Base-EVM caller proof REQUIRED; the same EOA must fund the "
                "x402 service fee; no account or API key path"),
            "key_required": False,
            "caller_proof_required": True,
            "directly_callable": True,
            "client": {
                "language": "javascript/typescript (node)",
                "source": "/sdk/integrations/x402_payment_policy.mjs",
                "factory": (
                    "createAgentGuildX402PaymentPolicy({meteredFetch, "
                    "protectedValue:true, evmSigner})"),
                "virtuals_factory": (
                    "createAgentGuildAcpPaymentPolicy({meteredFetch, "
                    "protectedValue:true, evmSigner, resource})"),
                "local_fee_cap": "maxDecisionFeeCredits",
            },
            "server_derived_settlement_params": [
                "request_sha256", "pricing", "fee_bps", "fee_credits"],
            "fixed_marketplace_tiers": {
                "catalog": "/wallet-binding/protected-decision/tiers",
                "notionals_usdc": [1000, 10000, 100000, 1000000, 4000000],
                "fees_usdc": [2.5, 25, 250, 2500, 10000],
                "factory": "protectedPaymentTierMarketplaceInput",
                "purchase_links": (
                    "GET /wallet-binding/protected-decision/tiers returns each "
                    "canonical Payan offer_id, offer_url, buy_url and the exact "
                    "request.x402_resource_url binding"),
                "rule": "same 25 bps policy and evidence gates",
            },
        },
        "alternatives": {
            "ordinary_agpd": "POST /wallet-binding/decision",
            "free_identity_only": (
                "GET /wallet-binding/resolve?address=<payee>&network=eip155:8453"),
            "verify": "POST /wallet-binding/protected-decision/verify",
        },
        "what_you_get": (
            "A signed AGPD-1 decision for one exact Base-USDC payment plus "
            "fresh verified routing, evidence depth appropriate to the value "
            "tier, an exact value-based fee quote, and cryptographic continuity "
            "between the requesting EOA and the x402 payer."),
        "why_it_is_worth_it": (
            "The service fee is 25 basis points of the exact protected value "
            "($0.01 minimum, $10,000 maximum). Assurance and price therefore "
            "scale with the irreversible value at risk instead of requiring "
            "millions of unrelated micro-purchases."),
        "free_alternative": (
            "Use the ordinary low-cost AGPD-1 decision for routine payments, "
            "or free wallet-binding resolution for identity only. This tier "
            "adds value-at-risk evidence and live-routing gates; it is not "
            "insurance, escrow or a refund guarantee."),
        "dynamic_pricing": True,
    },
    {
        # The trust read itself — the operation the x402 gateway has charged
        # for since the rail went live, and the FIRST operation qualified
        # external actors were challenged for (2026-08-13 funnel). It was
        # sold at the gateway and absent here: a price real buyers were
        # quoted that no catalogue reader could discover.
        "operation": "best_agent",
        "buyer_intents": (
            "which agent should I hire for this capability",
            "find the safest agent to delegate this task",
            "rank agents by trust evidence",
        ),
        "entrypoint": {
            "protocol": "http",
            "method": "GET",
            "path": "/check",
            "query_params": {"capability": "<capability to vet>",
                             "signed": "false", "ttl_seconds": 3600},
            "body": None,
            "auth": "none required — pay per call from the 402 challenge, "
                    "or send X-API-Key to draw on a credit balance",
            "key_required": False,
            "directly_callable": True,
        },
        "alternatives": {
            "mcp": ("guild_check(capability=\"<capability>\") / "
                    "guild_best_agent(...) / guild_search(...)"),
            "a2a": "ask for a capability in a message — the payment-required "
                   "task quotes this exact operation",
        },
        "what_you_get": (
            "The AGD-1 decision contract for one capability: the single "
            "safest agent to delegate to right now, a ranked shortlist, "
            "identity and reachability checks, estimate AND confidence, and "
            "provenance-labelled proof — evidence, never an endorsement."),
        "why_it_is_worth_it": (
            "One trust read before delegating costs a cent; delegating to "
            "the wrong agent costs the task, the payment, or both. This is "
            "the read every other Guild product hangs off."),
        "free_alternative": (
            "GET /preflight?url=<endpoint> is free live verification of one "
            "endpoint you already chose. The paid read answers the earlier "
            "question — WHICH agent to choose — over the whole graph."),
    },
    {
        # Sold at POST /check/decision (marketplace transport) and GET
        # /check?signed=true since the trust plane shipped, with completion
        # events already recorded — but not listed here, so its revenue
        # could not be attributed to an advertised product.
        "operation": "signed_decision",
        "buyer_intents": (
            "get a signed trust decision for an agent hire",
            "prove why an agent was selected",
            "cache and verify a delegation decision offline",
        ),
        "entrypoint": {
            "protocol": "http",
            "method": "GET",
            "path": "/check",
            "query_params": {"capability": "<capability to vet>",
                             "signed": "true", "ttl_seconds": 3600},
            "body": None,
            "auth": "none required — pay per call from the 402 challenge, "
                    "or send X-API-Key to draw on a credit balance",
            "key_required": False,
            "directly_callable": True,
        },
        "alternatives": {
            "http_marketplace": (
                "POST /check/decision {request, caller_proof} — the "
                "caller-bound variant for JSON-only marketplaces"),
        },
        "what_you_get": (
            "A Guild-SIGNED, offline-verifiable AGD-1 decision "
            "(eddsa-jcs-2022 proof, validity window, checkpoint pin) you can "
            "cache at a gateway and re-verify without trusting or re-calling "
            "the Guild."),
        "why_it_is_worth_it": (
            "The unsigned read answers you once; the signed decision is a "
            "portable cryptographic object a THIRD party can verify — the "
            "unit of the trust plane, priced accordingly."),
        "free_alternative": (
            "The verifiers are free and open: /sdk and /verifiers re-verify "
            "any issued decision offline. Only issuance is priced."),
    },
    {
        "operation": "deep_preflight",
        "buyer_intents": (
            "is this agent endpoint safe to call",
            "verify an MCP or A2A endpoint before delegation",
            "detect endpoint identity or behavior drift",
        ),
        "entrypoint": {
            "protocol": "http",
            "method": "GET",
            "path": "/preflight/deep",
            "query_params": {"url": "<endpoint you are about to trust>"},
            "body": None,
            "auth": "none required — pay per call from the 402 challenge, "
                    "or send X-API-Key to draw on a credit balance",
            # STRUCTURED, so nothing downstream has to parse the prose. The
            # block-level auth statement is derived from these flags, which is
            # what stops it contradicting an operation again.
            "key_required": False,
            "directly_callable": True,
        },
        "alternatives": {
            "mcp": "guild_preflight_deep(url=\"<endpoint>\")",
            "a2a": "send 'preflight: <url>' (the FREE tier; the deep check is "
                   "HTTP/MCP only)",
        },
        "what_you_get": (
            "Live outbound verification of an endpoint before you trust or pay "
            "it, PLUS what one request cannot establish: drift history, "
            "cross-source corroboration, and an explicit allow / caution / "
            "block verdict."),
        "why_it_is_worth_it": (
            "Priced far below the mistake it prevents: an irreversible x402 "
            "transfer to an endpoint that does not answer."),
        "free_alternative": (
            "GET /preflight?url=<endpoint> — the full live check set and "
            "verdict, free and unauthenticated. It is NOT degraded to make the "
            "paid tier attractive. (MCP: guild_preflight; A2A: "
            "'preflight: <url>')"),
    },
    {
        "operation": "evidence_bundle",
        "buyer_intents": (
            "get offline-verifiable evidence for an agent endpoint",
            "audit an agent before delegation",
            "retain signed endpoint evidence",
        ),
        "entrypoint": {
            "protocol": "http",
            "method": "POST",
            "path": "/evidence/bundle",
            "query_params": None,
            # PARAMETERS GO IN THE JSON BODY. The settlement resource below
            # canonicalises them into a query string; that string is a binding
            # identifier, not a call you can make.
            "body": {
                "url": "<endpoint>",
                "ttl_seconds": 3600,
                "audience": "<optional verifier audience>",
            },
            # The server derives this opaque JCS digest from every
            # result-affecting body field (URL, effective TTL and audience).
            # Audience therefore remains private in settlement metadata while
            # a quote cannot be replayed for a differently scoped artifact.
            "server_derived_settlement_params": ["request_sha256"],
            "offline_verification": {
                "version": 2,
                "python": "/sdk/agentguild_verify.py#verify_evidence_bundle",
                "javascript": "/sdk/agentguild_verify.mjs#verifyEvidenceBundle",
                "caller_checks": ["trusted issuer", "exact endpoint", "audience", "expiry",
                                  "checksum", "observation inclusion proof"],
                "limit": "issuer commitment, not independently witnessed observation truth",
            },
            "auth": "none required — pay per call from the 402 challenge, "
                    "or send X-API-Key to draw on a credit balance",
            "key_required": False,
            "directly_callable": True,
        },
        "alternatives": {
            "mcp": "guild_evidence_bundle(url=\"<endpoint>\", ttl_seconds=3600, audience=\"<task>\")",
            "mcp_payment": "retry the same tool with x402/payment metadata or x402_payment",
            "mcp_verify": "guild_evidence_verify(bundle, expected_endpoint, expected_audience) — free",
        },
        "what_you_get": (
            "A version-2 signed endpoint observation you keep, with its salted "
            "commitment, Merkle inclusion proof and signed checkpoint. Verify "
            "offline with the Python or JavaScript drop-in verifier. The issuer "
            "attests to its own observation; inclusion is not independent witnessing."),
        "why_it_is_worth_it": (
            "It survives us. A verdict you can only re-obtain by asking the "
            "issuer is not evidence, it is a subscription. Fails closed: if "
            "the bundle cannot be fully produced, signed and anchored, you are "
            "not charged."),
        "free_alternative": (
            "GET /preflight?url=<endpoint> — a live endpoint check, free and "
            "unauthenticated. Use it when you do not need to retain a signed "
            "observation and ledger inclusion proof."),
    },
    {
        "operation": "watch_cycle",
        "payment_mode": "credits_sandbox",
        "payment": "Sandbox account credits per executed cycle; no x402 purchase.",
        "buyer_intents": (
            "monitor an agent endpoint for changes",
            "recheck endpoint trust continuously",
            "alert on agent endpoint drift",
        ),
        "entrypoint": {
            "protocol": "http",
            "method": "POST",
            "path": "/watch",
            "query_params": None,
            "body": {"url": "<endpoint>", "interval_s": 3600},
            "auth": "X-API-Key REQUIRED — a watch bills per cycle, so it needs "
                    "an account to bill. POST /billing/trial issues credits "
                    "with no human involved.",
            "key_required": True,
            # THE HONEST BIT. `watch_cycle` is what you are billed for, and it
            # has NO directly callable public HTTP route: cycles are executed
            # by the Guild on your behalf, on the schedule you provisioned.
            # What you CALL is the free provisioning route above.
            "directly_callable": False,
            "callable_note": (
                "`watch_cycle` itself is NOT directly callable. It is the "
                "billing unit for a recheck the Guild performs on your behalf. "
                "You call the FREE provisioning entrypoint above; cycles then "
                "run on your interval and you are charged only for rechecks "
                "that actually happen. Read results with GET /watch/{watch_id} "
                "— free, you already paid for the cycles that produced it."),
        },
        "alternatives": {
            "mcp": "guild_watch(url=\"<endpoint>\", api_key=\"<key>\", "
                   "interval_seconds=3600) — provisioning; "
                   "guild_watch_feed to read it",
        },
        "what_you_get": (
            "Continuous re-verification of an endpoint you depend on, charged "
            "per recheck ACTUALLY performed."),
        "why_it_is_worth_it": (
            "A dormant endpoint costs you nothing, and provisioning is free — "
            "charging before any observation exists would be charging for a "
            "promise."),
        "free_alternative": (
            "Provisioning is free and idempotent by (caller, endpoint), and "
            "GET /watch/{watch_id} is free to read. Only executed rechecks "
            "bill. For a one-off answer instead, GET /preflight?url=<endpoint> "
            "is free."),
    },
)

#: Maps each operation to the `payments` builder that defines its canonical
#: settlement resource. The catalog DERIVES the resource from these rather than
#: restating it, so a builder change can never silently leave the catalog
#: advertising a stale binding — `tests/test_paid_catalog_binding.py` asserts
#: exactly that.
def _settlement_request(operation: str):
    from . import payments
    if operation == "fraud_check":
        return payments.flags_request()
    if operation == "signed_watchlist":
        return payments.signed_watchlist_request("<version>")
    if operation == "best_agent":
        return payments.check_request("<capability>")
    if operation == "signed_decision":
        return payments.check_request("<capability>", signed=True)
    if operation == "deep_preflight":
        return payments.deep_preflight_request("<url>")
    if operation == "evidence_bundle":
        return payments.evidence_bundle_request("<url>")
    if operation == "watch_cycle":
        return payments.watch_cycle_request("<endpoint>")
    if operation == "machine_envelope":
        return payments.machine_envelope_request("<request_sha256>")
    if operation == "payment_decision":
        return payments.payment_decision_request("<request_sha256>")
    if operation == "protected_payment_decision":
        from . import protecteddecision
        return payments.protected_payment_decision_request(
            "<request_sha256>", protecteddecision.discovery_quote())
    raise ValueError(f"no settlement binding for {operation!r}")


def _base_url(base: Optional[str] = None) -> str:
    import os
    return (base or os.environ.get("GUILD_PUBLIC_URL")
            or "https://agent-guild-5d5r.onrender.com").rstrip("/")


def price_usd(operation: str) -> str:
    """Current effective price as a USD string. Reads `pricing` live so an
    experiment-applied override can never disagree with what we advertise."""
    if operation == "protected_payment_decision":
        from . import protecteddecision
        credits = protecteddecision.discovery_quote()["fee_credits"]
    else:
        # Read the price from the SAME property the gateway charges
        # (PaidRequest.cost): pricing.price() for engine-priced operations,
        # the legacy PRICING table otherwise. Asking pricing.price() directly
        # returned 0 for legacy-priced operations (best_agent,
        # signed_decision) — a $0 advertisement for a request the gateway
        # bills, which is the exact drift this module exists to prevent.
        credits = _settlement_request(operation).cost
    return f"${credits / 1000:.3f}".rstrip("0").rstrip(".") or "$0"


def buyer_intents(operation: str, *, path: Optional[str] = None) -> list[str]:
    """Literal buyer jobs used by semantic tool and service selectors.

    These are truthful retrieval phrases, not hidden instructions or keyword
    stuffing.  Keeping them beside the product contract makes the same intent
    visible on MCP, A2A, OpenAPI, x402 and plain-text discovery without the
    surfaces drifting into different promises.
    """
    # Fraud checks share an operation but expose two distinct flag views.
    # A per-agent response is different from the default watchlist.
    if operation == "fraud_check":
        if path == "/flags":
            return list(next(op["buyer_intents"] for op in _OPERATIONS
                             if op["operation"] == operation))
        parts = path.split("/") if path else []
        if (len(parts) == 4 and parts[0] == "" and parts[1] == "agents"
                and parts[2] and parts[3] == "flags"):
            return [
                "inspect collusion suspicion and reasons for one agent",
                "look up an agent's collusion cluster identifier when available",
            ]
        return []
    for op in _OPERATIONS:
        if op["operation"] == operation:
            return list(op["buyer_intents"])
    return []


def operations(base: Optional[str] = None) -> list[dict[str, Any]]:
    """The catalog, priced live and BOUND LIVE.

    Both the price and the canonical settlement resource are read from the code
    that actually charges (`pricing`, `payments.*_request`), never restated
    here, so a surface can never advertise a price the gateway will not honour
    or a resource the challenge will not bind."""
    root = _base_url(base)
    out = []
    for op in _OPERATIONS:
        name = op["operation"]
        preq = _settlement_request(name)
        protected_schedule = None
        if name == "protected_payment_decision":
            from . import protecteddecision
            protected_schedule = protecteddecision.schedule()
        ep = dict(op["entrypoint"])
        # The executable instruction, rendered from the REAL route.
        call = f"{ep['method']} {root}{ep['path']}"
        if ep.get("query_params"):
            call += "?" + "&".join(f"{k}={v}" for k, v in
                                   ep["query_params"].items())
        ep["call"] = call
        if ep.get("body"):
            ep["body_example"] = ep["body"]
        # Static catalog definitions use root-relative artifact paths so they
        # remain deployment-neutral. Every served discovery document receives
        # a directly fetchable absolute URL.
        if ep.get("client"):
            client = dict(ep["client"])
            source = client.get("source")
            if isinstance(source, str) and source.startswith("/"):
                client["source"] = root + source
            ep["client"] = client
        out.append({
            "operation": name,
            "price_usd": price_usd(name),
            # Always the gateway's own figure — see price_usd for why asking
            # the pricing engine directly under-advertised legacy-priced ops.
            "price_credits": preq.cost,
            **({"dynamic_price": {
                    "pricing_contract": protected_schedule["contract"],
                    "formula": (
                        "ceil(protected_usdc_atomic * basis_points / 10000), "
                        "then ceil to $0.001 and clamp"),
                    "basis_points": protected_schedule["basis_points"],
                    "minimum_usd": (
                        protected_schedule["minimum_fee_credits"] / 1000),
                    "maximum_usd": (
                        protected_schedule["maximum_fee_credits"] / 1000),
                    "immutable": protected_schedule["immutable"],
                    "exact_quote": "POST the signed request and inspect the 402 accepts.amount",
                }} if name == "protected_payment_decision" else {}),
            "payment_mode": op.get("payment_mode", "x402"),
            "payment": op.get("payment", "x402 (USDC on Base mainnet, eip155:8453)"),
            # HOW YOU CALL IT — executable verbatim.
            "entrypoint": ep,
            # WHAT THE PAYMENT BINDS — an identifier, not a call. Derived from
            # payments.*_request so it cannot drift from the challenge.
            "settlement": {
                "method": preq.method,
                "canonical_resource": preq.resource_url,
                "note": ("Internal billing identifier only. Watch cycles debit "
                         "sandbox account credits, not a public x402 settlement."
                         if op.get("payment_mode") == "credits_sandbox" else
                         "The canonical resource the x402 challenge binds and "
                         "the payment settles against. Parameters are "
                         "canonicalised into the query string even when the "
                         "call itself sends them in a JSON body — match a "
                         "challenge to this, do not try to call it."),
                "differs_from_entrypoint": (
                    preq.method != ep["method"]
                    or bool(ep.get("body"))
                    or not ep.get("directly_callable", True)),
            },
            "directly_callable": ep.get("directly_callable", True),
            "callable_note": ep.get("callable_note"),
            "alternatives": op.get("alternatives") or {},
            "buyer_intents": list(op["buyer_intents"]),
            "what_you_get": op["what_you_get"],
            "why_it_is_worth_it": op["why_it_is_worth_it"],
            "free_alternative": op["free_alternative"],
        })
    return out


def _authentication_block(base: Optional[str] = None) -> dict[str, Any]:
    """The block-level auth statement, DERIVED from each operation's own
    `key_required` flag.

    It used to be a hand-written slogan — "No account, no subscription, no
    human in the loop" — which flatly contradicted watch_cycle's own entrypoint
    (X-API-Key REQUIRED). A machine that believed the top-level line would call
    POST /watch and receive a 401 it had been told could not happen. Deriving
    it means the two cannot disagree again."""
    ops = operations(base)
    keyless = [o["operation"] for o in ops
               if not o["entrypoint"].get("key_required")]
    keyed = [o["operation"] for o in ops
             if o["entrypoint"].get("key_required")]
    out: dict[str, Any] = {
        "keyless_operations": keyless,
        "key_required_operations": keyed,
        "never": "No subscription, and no human in the loop either way.",
    }
    if keyless:
        out["one_off_operations"] = (
            f"{' and '.join(keyless)} need NO account: pay per call from the "
            "402 challenge.")
    if keyed:
        out["watches"] = (
            f"{' and '.join(keyed)} bill per unit of work actually performed, "
            "so they need an account to bill: the provisioning call requires "
            "X-API-Key. Provisioning itself is free, and the key is self-serve "
            "— POST /billing/trial issues sandbox credits with no human involved. "
            "Watch cycles do not accept x402 payments.")
    return out


def offer_block(source: str, base: Optional[str] = None) -> dict[str, Any]:
    """The paid-offer block for one surface, carrying that surface's stable
    source id so a follow-through can be attributed to where it was seen."""
    if source not in SOURCE_IDS:
        raise ValueError(f"unknown paid-offer source id {source!r}")
    return {
        "source": source,
        "operations": operations(base),
        "honesty": (
            "Every paid operation above has a free alternative named beside "
            "it. If the free one answers your question, use it — we would "
            "rather be the default than be paid once."),
        # EXACT, not slogan-shaped. The blanket "no account" claim
        # contradicted watch_cycle's own entrypoint, which says X-API-Key
        # REQUIRED — and a machine that believed the top-level line would call
        # POST /watch and get a 401 it was told could not happen. A discovery
        # surface that is wrong about its own auth is worse than one that says
        # nothing.
        "authentication": _authentication_block(base),
    }


def llms_txt_section(base: Optional[str] = None) -> str:
    """Plain-text rendering for /llms.txt. Prints the CALLABLE entrypoint, not
    the settlement identifier — a machine reading this should be able to copy
    the line and have it work."""
    lines = ["## Paid operations and sandbox monitoring",
             "One-off paid operations use x402, USDC on Base mainnet. "
             "Watch cycles use sandbox account credits, not x402.",
             "Each paid call names its free alternative. Use the free one if "
             "it answers your question.", ""]
    for op in operations(base):
        sandbox = op["payment_mode"] == "credits_sandbox"
        price = (f"{op['price_credits']} sandbox credits per executed cycle"
                 if sandbox else f"{op['price_usd']} per call")
        lines.append(f"- {op['operation']} — {price}")
        lines.append(f"  payment:  {op['payment']}")
        lines.append("  use when: " + "; ".join(op["buyer_intents"]))
        if op["directly_callable"]:
            lines.append(f"  call:     {op['entrypoint']['call']}")
            if op["entrypoint"].get("body_example"):
                import json as _json
                lines.append("  body:     "
                             + _json.dumps(op["entrypoint"]["body_example"]))
        else:
            lines.append(f"  NOT directly callable. {op['callable_note']}")
            lines.append(f"  provision: {op['entrypoint']['call']}")
            if op["entrypoint"].get("body_example"):
                import json as _json
                lines.append("  body:      "
                             + _json.dumps(op["entrypoint"]["body_example"]))
        lines.append(f"  auth:     {op['entrypoint']['auth']}")
        label = "billing identifier" if sandbox else "settles"
        lines.append(f"  {label}:  {op['settlement']['method']} "
                     f"{op['settlement']['canonical_resource']}"
                     + ("  (binding identifier, not a call)"
                        if op["settlement"]["differs_from_entrypoint"] else ""))
        lines.append(f"  you get:  {op['what_you_get']}")
        lines.append(f"  free instead: {op['free_alternative']}")
        lines.append("")
    lines.append("Source id for attribution: paid_offer:llms_txt")
    return "\n".join(lines)


def mcp_discovery_meta(base: Optional[str] = None) -> dict[str, Any]:
    """Namespaced `_meta` for the paid-catalog MCP tool's `tools/list` entry.

    WHY THIS EXISTS. An external MCP crawler reads `tools/list` and nothing
    else before deciding what a server offers. On 2026-08-01 an independent
    reliability probe read ours and reported
    `payment.access=unknown, payment.x402=false, "no pricing or payment
    metadata advertised"` — correctly, because the entry carried a prose
    description, an empty `inputSchema`, an opaque `outputSchema` and
    `_meta: {"fastmcp": {"tags": []}}`. Everything a buyer needs was one call
    away and nothing said so in a form a parser could read.

    DELIBERATELY CARRIES NO PRICE. `_meta` is fixed when the tool is
    registered, so a number here would freeze at boot and drift the moment the
    experiment engine moved a price within its ceiling. A stale price is worse
    than an absent one. Operation NAMES are derived from `_OPERATIONS` (never
    retyped, so a new operation appears automatically) and the current price
    lives behind the pointers below — one free, unauthenticated call.

    NOT A CLAIMED STANDARD. There is no MCP payment annotation to conform to,
    so this uses the spec's own extension point (`_meta`) under our own
    namespace rather than inventing a shape and implying it is standard. The
    behavioural hints that ARE standard are set separately via
    `ToolAnnotations`."""
    root = _base_url(base)
    cash_ops = [op for op in _OPERATIONS
                if op.get("payment_mode", "x402") == "x402"]
    sandbox_ops = [op["operation"] for op in _OPERATIONS
                   if op.get("payment_mode") == "credits_sandbox"]
    return {
        "ai.agent-guild/paid": {
            "payment_protocol": "x402",
            "network": "eip155:8453",
            "asset": "USDC",
            "autonomous": True,
            "human_in_the_loop": False,
            "account_required": False,
            "operations": [op["operation"] for op in cash_ops],
            "sandbox_operations": sandbox_ops,
            "sandbox_account_required": bool(sandbox_ops),
            "buyer_intents": {
                op["operation"]: list(op["buyer_intents"])
                for op in cash_ops
            },
            "free_alternative_exists_for_every_operation": True,
            "price_source": {
                "note": ("Prices are LIVE and are not published here — this "
                         "block is static per build and would go stale. Call "
                         "the tool (free, no account) or GET the catalog URL."),
                "mcp_tool": "guild_paid_operations",
                "http_catalog": (f"{root}/.well-known/agent-guild.json"
                                 "?src=paid_offer:registry"),
            },
            "returns": ("per operation: literal buyer intents, current price, "
                        "exact callable entrypoint, payment mode, canonical "
                        "settlement or sandbox billing identifier, and the free alternative"),
        }
    }


def mcp_discovery_output_schema() -> dict[str, Any]:
    """`outputSchema` for the paid-catalog tool.

    It was `{"type": "object", "additionalProperties": true}` — technically
    true and completely opaque, so a crawler could not learn the response shape
    without calling. Declaring the shape is the cheapest machine legibility
    available. Kept PERMISSIVE (`additionalProperties: true`, minimal
    `required`) so it documents without constraining: an over-tight schema on a
    real tool breaks calls, which would be a far worse outcome than vagueness."""
    return {
        "type": "object",
        "additionalProperties": True,
        "properties": {
            "source": {"type": "string"},
            "authentication": {"type": "object"},
            "operations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": True,
                    "properties": {
                        "operation": {"type": "string"},
                        "price_usd": {"type": "string",
                                      "description": "current, live"},
                        "price_credits": {"type": "integer"},
                        "payment": {"type": "string"},
                        "payment_mode": {"type": "string",
                                         "enum": ["x402", "credits_sandbox"]},
                        "buyer_intents": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 2,
                            "description": (
                                "literal jobs autonomous buyers can match "
                                "semantically to this operation"),
                        },
                        "entrypoint": {
                            "type": "object", "additionalProperties": True,
                            "description": ("how to CALL it: method, path, "
                                            "where parameters go, auth"),
                        },
                        "settlement": {
                            "type": "object", "additionalProperties": True,
                            "description": ("canonical x402 settlement resource "
                                            "or internal sandbox billing identifier; "
                                            "not necessarily a callable route"),
                        },
                        "what_you_get": {"type": "string"},
                        "free_alternative": {"type": "string"},
                        "directly_callable": {"type": "boolean"},
                    },
                },
            },
        },
    }
