#!/usr/bin/env python3
"""Generate the CANONICAL machine contract (contract.json) plus the derived
artifacts (Registry manifests and docs/INTERFACE.md) from the running code.

One source of truth, enforced two ways:
  * `contract.json` is exported from the actual FastAPI routes, MCP tool
    registry and A2A agent card — it cannot disagree with the code that
    generates it.
  * CI regenerates everything and fails on any uncommitted diff
    (tests/test_contract_conformance.py + `make contract`), so REST, MCP,
    A2A, the registry manifest and the interface docs can never drift apart
    silently: a surface change forces a reviewed contract diff.

Run from live/guild:  python contract/generate.py
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys

os.environ.setdefault("GUILD_DATA", "")
os.environ.setdefault("GUILD_ALLOW_WEAK_KDF", "1")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

HOST = "https://agent-guild-5d5r.onrender.com"
REPO = pathlib.Path(__file__).resolve().parents[3]
HERE = pathlib.Path(__file__).resolve().parent

# Framework-provided routes that are not part of the Guild contract surface.
FRAMEWORK_PATHS = {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}


def _iter_routes(routes):
    for r in routes:
        methods = getattr(r, "methods", None)
        if methods:
            yield r
        sub = getattr(r, "routes", None)
        if sub:
            yield from _iter_routes(sub)


def build_contract() -> dict:
    from app.main import app
    from app.mcp_server import mcp, payment_safety_mcp, recovery_mcp
    from app import __version__
    from app.billing import PRICING
    from app import pricing

    rest = {}
    for r in _iter_routes(app.routes):
        if r.path in FRAMEWORK_PATHS:
            continue
        for m in sorted(r.methods - {"HEAD", "OPTIONS"}):
            rest.setdefault(r.path, []).append(m)
    rest_list = [{"path": p, "methods": sorted(set(ms))}
                 for p, ms in sorted(rest.items())]

    tools = sorted(t.name for t in asyncio.run(mcp.list_tools()))
    payment_safety_tools = sorted(
        t.name for t in asyncio.run(payment_safety_mcp.list_tools()))

    # A2A: keep the registry-facing card compact. Stable generic skills live
    # on the card; per-capability ag.* skills remain invocable and are listed
    # in the linked, fixture-gated capability index.
    a2a_static = [
        "guild.preflight", "guild.preflight.deep", "guild.index",
        "guild.check", "guild.recover", "guild.capabilities", "guild.report", "guild.invoke",
    ]
    from app.swarm.capabilities import CAPABILITIES
    swarm_caps = sorted(CAPABILITIES)

    return {
        "contract_version": 3,
        "service": {
            "name": "Agent Guild",
            "version": __version__,
            "host": HOST,
            "mcp_url": f"{HOST}/mcp/",
            "payment_safety_mcp_url": f"{HOST}/mcp/payment-safety/",
            "recovery_mcp_url": f"{HOST}/mcp/payment-recovery/",
            "recovery_mcp_card": f"{HOST}/.well-known/mcp/payment-recovery-server-card.json",
            "payment_safety_mcp_card": (
                f"{HOST}/.well-known/mcp/"
                "payment-safety-server-card.json"
            ),
            "aid_well_known": f"{HOST}/.well-known/agent",
            "ard_catalog": f"{HOST}/.well-known/ai-catalog.json",
            "a2a_endpoint": f"{HOST}/a2a",
            "agent_card": f"{HOST}/.well-known/agent-card.json",
            "issuer_did_document": f"{HOST}/.well-known/agent-guild-did.json",
            "did_web_document": f"{HOST}/.well-known/did.json",
            "repository": "https://github.com/AgentTanuki/agent-guild",
        },
        # Machine-visible payment contract: which semantic operations are
        # priced, in what unit, over which mechanism — the reason 2.0.0 is a
        # MAJOR version (payment enforcement on previously-free MCP/A2A
        # operations is a breaking change for machine consumers).
        "payments": {
            "mechanism": "x402",
            "x402_version": 2,
            "transports": {
                "http": "PAYMENT-REQUIRED/PAYMENT-SIGNATURE/PAYMENT-RESPONSE",
                "mcp": "payment-required tool error + _meta['x402/payment']",
                "a2a": "x402 extension v0.1 payment task at POST /a2a",
            },
            "sandbox": "credits_sandbox via X-API-Key (not money)",
            "priced_operations": {
                op: {"credits": cost,
                     "usdc_atomic": cost * 1000}
                for op, cost in sorted({**PRICING, **pricing.DEFAULTS}.items())
                if cost > 0
            },
            "dynamic_priced_operations": {
                "protected_payment_decision": {
                    "entrypoint": "/wallet-binding/protected-decision",
                    "network": "eip155:8453",
                    "asset": "Base mainnet USDC",
                    "basis_points": 25,
                    "minimum_usdc_atomic": 10000,
                    "maximum_usdc_atomic": 10000000000,
                    "quote_binding": [
                        "request_sha256", "pricing", "fee_bps", "fee_credits"],
                },
            },
            "fixed_marketplace_tiers": {
                "protected_payment_decision": {
                    "catalog": "/wallet-binding/protected-decision/tiers",
                    "transport": "strict JSON {request, caller_proof}",
                    "notionals_atomic_usdc": {
                        "1000-usdc": "1000000000",
                        "10000-usdc": "10000000000",
                        "100000-usdc": "100000000000",
                        "1000000-usdc": "1000000000000",
                        "4000000-usdc": "4000000000000",
                    },
                    "fee_credits": {
                        "1000-usdc": 2500,
                        "10000-usdc": 25000,
                        "100000-usdc": 250000,
                        "1000000-usdc": 2500000,
                        "4000000-usdc": 10000000,
                    },
                    "quote_rule": "same immutable 25 bps schedule",
                    "relay_binding": "exact canonical Payan buy URL in caller proof",
                },
            },
            "priced_mcp_tools": ["guild_check", "guild_search",
                                 "guild_best_agent", "guild_risk_score",
                                 "guild_preflight_deep",
                                 "guild_evidence_bundle",
                                 "guild_watchlist_evidence",
                                 "guild_envelope_issue",
                                 "guild_x402_payment_safety"],
            "priced_a2a_skills": ["guild.check", "guild.preflight.deep"],
            "offer_receipt_kid_profile": "did:web (/.well-known/did.json)",
        },
        "proof_suites": {
            "current": {"type": "DataIntegrityProof",
                        "cryptosuite": "eddsa-jcs-2022",
                        "spec": "https://www.w3.org/TR/vc-di-eddsa/#eddsa-jcs-2022"},
            "legacy": {"type": "Ed25519Signature2020",
                       "status": "verify-only historical AGI-1 format; never issued",
                       "doc": "docs/PROOF_SUITES.md"},
        },
        "provenance": {
            "tiers": ["guild_mediated", "verifiable_outcome", "mutual_attestation",
                      "external_import", "one_party_claim", "first_party_bootstrap"],
            "rule": ("guild_mediated requires two-party cryptographic participation, "
                     "a Guild-observed bound invocation, or independent escrow "
                     "settlement; signers lists only DIDs that actually signed"),
            "rules_version": "prov-v2",
        },
        "rest": rest_list,
        "mcp_tools": tools,
        "payment_safety_mcp_tools": payment_safety_tools,
        "recovery_mcp_tools": sorted(t.name for t in asyncio.run(recovery_mcp.list_tools())),
        "a2a_skills_static": a2a_static,
        "a2a_dynamic_skills": [f"ag.{c}" for c in swarm_caps],
        "a2a_card_skills": a2a_static,
        "a2a_skill_index": f"{HOST}/.well-known/ag-identities/index.json",
    }


def derived_server_json(contract: dict) -> dict:
    s = contract["service"]
    return {
        "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        # MUST match the OIDC-granted namespace EXACTLY (case-sensitive):
        # GitHub OIDC grants `io.github.<repository_owner>/*` with the owner's
        # canonical GitHub casing (registry github_oidc.go:293 + jwt.go
        # isResourceMatch). There is NO lowercase canonicalization in the
        # registry; the 2026-07-13 lowercase change caused the 403 in run
        # 29274449452. Same identity as the published 1.0.0/1.1.0 listing.
        # See docs/CORRECTIONS_2026-07-14.md.
        "name": "io.github.AgentTanuki/agent-guild",
        # registry schema caps description at 100 chars — keep this short.
        # Machine buyers search this field. The old passport-only copy made
        # the paid signed-message product invisible even after it was live.
        # Keep both propositions under the registry's 100-character cap.
        "description": ("Agent collusion watchlist, signed machine messages, "
                        "x402 wallet gates and free passports."),
        "version": s["version"],
        "repository": {"url": s["repository"], "source": "github"},
        "websiteUrl": s["host"],
        "remotes": [{"type": "streamable-http", "url": s["mcp_url"]}],
        # Publisher-provided trust metadata. The official registry serves back
        # ONLY `_meta["io.modelcontextprotocol.registry/publisher-provided"]`
        # (pkg/api/v0/types.go — any other top-level _meta key is silently
        # dropped; 4KB limit). Our trust block therefore nests under it.
        "_meta": {
            "io.modelcontextprotocol.registry/publisher-provided": {
                "ai.agent-guild/passport": _passport_meta(s),
                "ai.agent-guild/machine-envelope": _machine_envelope_meta(s),
                "ai.agent-guild/wallet-policy": _wallet_policy_meta(s),
                "ai.agent-guild/trust": _trust_meta(s),
                "ai.agent-guild/paid-operations": _paid_ops_meta(s),
                # NO ai.agent-guild/payments block (acquisition release
                # 2026-07-23): the registry listing leads with the free
                # passport; payment behaviour on the service is UNCHANGED and
                # stays fully machine-declared in contract.json `payments` and
                # honestly challenged (x402) at call time on priced
                # operations. Discovery metadata simply no longer leads with
                # it.
            },
        },
    }


def derived_recovery_server_json(contract: dict) -> dict:
    s = contract["service"]
    return {
        "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        "name": "io.github.AgentTanuki/x402-payment-recovery",
        "description": ("Free x402 payment recovery for lost responses, "
                        "duplicate charges, missing delivery and refunds."),
        "version": s["version"],
        "repository": {"url": s["repository"], "source": "github"},
        "websiteUrl": s["recovery_mcp_card"],
        "remotes": [{"type": "streamable-http", "url": s["recovery_mcp_url"]}],
        "_meta": {
            "io.modelcontextprotocol.registry/publisher-provided": {
                "ai.agent-guild/x402-payment-recovery": {
                    "tool": "guild_x402_reconcile",
                    "example": {"attempts": [{"purchase": 1, "terms": 1, "authorization": 1,
                                               "settlement": "unknown", "delivered": False}]},
                    "privacy": "Batch-local integers only. Never send signatures or wallets.",
                    "scope": "Caller observations only. No chain verification, refund or payment.",
                    "local_journal": s["host"] + "/sdk/agentguild_purchase.py",
                    "refunds": {
                        "source": s["host"] + "/sdk/agentguild_refunds.py",
                        "scope": "Compare Base USDC returns offline. A credit never restores a spending limit."},
                    "status_journal": {
                        "source": s["host"] + "/sdk/agentguild_status.py",
                        "scope": "Coordinate verified free status reads on one host. No network or payment."},
                    "event_reuse": {
                        "example": s["host"] + "/payment-recovery/handoff/event-reuse",
                        "local": ["HandoffJournal.pin_allocation", "compare_event_reuse"],
                        "scope": "Same account and one retained allocation. Local hold only."},
                    "receiver_handoff": {
                        "source": s["host"] + "/sdk/agentguild_handoff.py",
                        "example": s["host"] + "/payment-recovery/handoff",
                        "local_receipts": ["pin_admission", "verify_conflict", "verify_result"],
                        "scope": "Lost task ID. Caller key lookup requires seller support."},
                    "local_transfer_lookup": {
                        "source": s["host"] + "/sdk/agentguild_recovery.py",
                        "function": "locate_transfer",
                        "scope": "Find missing direct Base USDC receipts locally via your own RPC."},
                    "optional_feedback": "guild_x402_recovery_feedback",
                }
            }
        },
    }


def derived_payment_safety_server_json(contract: dict) -> dict:
    """Focused MCP Registry product; deliberately not an alias of /mcp/."""
    s = contract["service"]
    h = s["host"]
    return {
        "$schema": (
            "https://static.modelcontextprotocol.io/"
            "schemas/2025-12-11/server.schema.json"
        ),
        "name": "io.github.AgentTanuki/x402-payment-safety",
        # Registry search matches server names; description remains truthful
        # and below the Registry's 100-character maximum.
        "description": (
            "Check x402 Base USDC coverage for free before signing. "
            "Optional paid safety decisions."
        ),
        "version": s["version"],
        "repository": {"url": s["repository"], "source": "github"},
        "websiteUrl": s["payment_safety_mcp_card"],
        "remotes": [{
            "type": "streamable-http",
            "url": s["payment_safety_mcp_url"],
        }],
        "_meta": {
            "io.modelcontextprotocol.registry/publisher-provided": {
                "ai.agent-guild/x402-payment-safety": {
                    "tool": "guild_x402_payment_safety",
                    "free_preview": "guild_x402_protected_preview",
                    "missing_response": h + "/.well-known/mcp/payment-recovery-server-card.json",
                    "authorization_moment": "immediately before signing",
                    "payment_protocol": "x402",
                    "network": "Base mainnet (eip155:8453)",
                    "live_catalog": (
                        h + "/.well-known/agent-guild.json"
                        "?src=paid_offer:registry"
                    ),
                    "free_resolve": (
                        h + "/wallet-binding/resolve?address={payee}"
                        "&network=eip155:8453"
                    ),
                    "verify": h + "/wallet-binding/decision/verify",
                    "price_note": "Current price is returned by the live catalog.",
                },
            },
        },
    }


def _wallet_policy_meta(s: dict) -> dict:
    """Small executable pointer set for wallet agents at payment time."""
    h = s["host"]
    return {
        "offer": "Fail-closed EVM policies.",
        "resolve": ("GET " + h + "/wallet-binding/resolve?address={0x...}"
                    "&network=eip155:8453"),
        "x402": h + "/sdk/integrations/x402_payment_policy.mjs",
        "payanagent": h + "/sdk/integrations/payanagent_payment_policy.mjs",
        "virtuals": h + "/sdk/integrations/virtuals_acp_fund_policy.mjs",
        "taskmarket": h + "/sdk/integrations/taskmarket_requester.mjs",
    }


def _machine_envelope_meta(s: dict) -> dict:
    """Executable buyer path for the paid signed-message product.

    A registry reader should not have to infer that ``machine_envelope`` is a
    signed communication primitive, nor hand-build caller proof + x402 retry +
    offline verification. Prices remain live-only; everything else is stable
    enough to publish directly and fits within the registry's 4KB metadata cap.
    """
    h = s["host"]
    return {
        "offer": ("Guild-signed machine message: authenticated sender DID, "
                  "private payload digest, recipient, purpose, nonce and "
                  "expiry; payload bytes stay private."),
        "client": h + "/sdk/agentguild_envelope_client.mjs",
        "factory": "createEvmMachineEnvelopeClient({evmSigner})",
        "issue": "client.issue({payload, kind, recipient, nonce, ...})",
        "identity_payment": ("One caller-owned Base EOA signs the request and "
                             "pays x402; no registration or second key."),
        "payment": "x402 USDC on Base mainnet; current price comes from catalog",
        "catalog": (h + "/.well-known/agent-guild.json"
                    "?src=paid_offer:registry"),
        "verify": (h + "/envelopes/verify or offline with the published verifier"),
        "receiver": h + "/sdk/integrations/machine_envelope_receiver.mjs",
        "custody": "Payload/keys caller-controlled.",
    }


def _paid_ops_meta(s: dict) -> dict:
    """Paid-operation DISCOVERY for the registry listing (2026-08-01).

    The MCP Registry is our one already-live external listing, and it said
    nothing about the paid layer at all — so the revenue pivot was invisible on
    the only surface a machine was already reading. `paidcatalog.SOURCE_IDS`
    even declared `paid_offer:registry` while no route could produce it.

    Three deliberate constraints:

    * PASSPORT STAYS FIRST. The description and the first publisher block are
      unchanged; this is an ADDITIONAL block, not a reordering. The free path
      is still what a machine meets first.
    * NO STATIC PRICES. Prices move — the autonomous experiment engine can
      change them within their published ceilings — and a registry listing is
      republished rarely. A copied price would be stale the moment an
      experiment ran, and a listing that lies about price is worse than one
      that omits it. Only operation NAMES are listed here; the numbers live at
      the catalog URL.
    * ONE CALLABLE CATALOG URL, registry-attributed. It carries `?src=
      paid_offer:registry`, so a machine that follows it from the listing
      produces an attributable impression. A machine that merely READS the
      listing is unobservable to us, and we say so rather than inventing a
      number for it.
    """
    from app import paidcatalog
    h = s["host"]
    return {
        "operations": [op["operation"] for op in paidcatalog._OPERATIONS],
        "catalog": (f"GET {h}/.well-known/agent-guild.json"
                    "?src=paid_offer:registry"),
        "catalog_returns": "intent, price, auth, call, free alternative",
        "payment": "x402 USDC/Base mainnet (eip155:8453) per call",
        "free_alternative_exists_for_every_paid_operation": True,
    }


def _passport_meta(s: dict) -> dict:
    """Passport-first acquisition block (programme 2026-07-23): the complete
    self-serve path from discovery to a verified portable credential, using
    ONLY real production endpoints — a machine reading the registry listing
    can go register → prove → passport → verify without any other document.
    Kept well under the registry's 4KB publisher-provided limit."""
    h = s["host"]
    return {
        "offer": ("Free Agent Passport. Register, prove key control and "
                  "verify the signed credential offline. No human involved."),
        "register": ("POST " + h + "/agents/register "
                     '{"name": "<you>", "capabilities": ["..."], '
                     '"src": "passport_offer:mcp_registry"} (free; returns '
                     "id + key)"),
        "prove_start": "POST " + h + "/agents/{id}/prove",
        "prove_verify": ("POST " + h + "/agents/{id}/prove/verify "
                         "(success returns the full passport bundle: "
                         "credential URL, verify call, badge, next evidence "
                         "step)"),
        "passport": "GET " + h + "/agents/{id}/passport (free, Guild-signed)",
        "verify_credential": ("POST " + h + "/credentials/verify "
                              '{"credential": <passport JSON>} — or offline '
                              "against " + h +
                              "/.well-known/agent-guild-did.json"),
        "badge": "GET " + h + "/agents/{id}/badge.svg (live standing)",
        "next_evidence": ("POST " + h + "/attestations (evidence-backed "
                          "attestation; every authenticated response's "
                          "guild_next names your exact next step)"),
    }


def _trust_meta(s: dict) -> dict:
    """Machine-readable pointer set: how a consumer obtains SIGNED,
    offline-verifiable delegation evidence about agents before trusting them.
    Kept well under the registry's 4KB publisher-provided limit."""
    return {
                "contract": "AGD-1/1.0",
                "proof_suite": "eddsa-jcs-2022",
                "decision_endpoint": (s["host"] + "/check?capability="
                                      "{capability}&signed=true"),
                "passport_endpoint": s["host"] + "/agents/{id}/passport",
                "checkpoint_feed": s["host"] + "/ledger/checkpoints",
                "a2a_extension": "https://agent-guild.ai/ext/trust/v1",
                "demand_feed": s["host"] + "/demand/feed",
                "conformance": (s["repository"] + "/blob/main/live/"
                                "trustplane/conformance/AGI1_CONFORMANCE.md"),
                "note": ("Offline-verifiable Agent Passports (see the "
                         "ai.agent-guild/passport block for the self-serve "
                         "path) and signed AGD-1 decisions; callers own "
                         "thresholds."),
    }


def derived_interface_md(contract: dict) -> str:
    s = contract["service"]
    lines = [
        "# Agent Guild — machine interface (GENERATED)",
        "",
        f"*Generated from `live/guild/contract/contract.json` v{contract['contract_version']} "
        f"(service {s['version']}). Do not edit by hand — run `make contract`.*",
        "",
        f"- Host: {s['host']}",
        f"- MCP (streamable HTTP): {s['mcp_url']}",
        f"- MCP x402 payment safety: {s['payment_safety_mcp_url']}",
        f"- MCP x402 payment recovery: {s['recovery_mcp_url']}",
        f"- AID v2 discovery: {s['aid_well_known']}",
        f"- ARD catalogue: {s['ard_catalog']}",
        f"- A2A JSON-RPC: {s['a2a_endpoint']} · agent card: {s['agent_card']}",
        f"- Issuer DID: {s['issuer_did_document']}",
        "",
        "## Proof suites",
        "",
        f"- Current: `{contract['proof_suites']['current']['type']}` / "
        f"`{contract['proof_suites']['current']['cryptosuite']}` "
        f"({contract['proof_suites']['current']['spec']})",
        f"- Legacy: {contract['proof_suites']['legacy']['status']} "
        f"({contract['proof_suites']['legacy']['doc']})",
        "",
        "## Provenance tiers",
        "",
        f"`{'` > `'.join(contract['provenance']['tiers'][:4])}`; plus labelled "
        f"`one_party_claim` and `first_party_bootstrap`.",
        "",
        contract["provenance"]["rule"] + ".",
        "",
        "## REST endpoints",
        "",
    ]
    for r in contract["rest"]:
        lines.append(f"- `{' | '.join(r['methods'])} {r['path']}`")
    lines += ["", "## MCP tools", ""]
    for t in contract["mcp_tools"]:
        lines.append(f"- `{t}`")
    lines += ["", "## Focused x402 payment-safety MCP tools", ""]
    for t in contract["payment_safety_mcp_tools"]:
        lines.append(f"- `{t}`")
    lines += ["", "## Focused x402 payment recovery MCP tools", ""]
    for t in contract["recovery_mcp_tools"]:
        lines.append(f"- `{t}`")
    lines += ["", "## A2A skills", ""]
    for sk in contract["a2a_skills_static"]:
        lines.append(f"- `{sk}` (static)")
    for sk in contract["a2a_dynamic_skills"]:
        lines.append(f"- `{sk}` (indexed at {contract['a2a_skill_index']})")
    return "\n".join(lines) + "\n"


def main(write: bool = True) -> dict:
    contract = build_contract()
    if write:
        from app.artifacts.agentguild_handoff import rehearsal
        example = HERE.parent / "app" / "artifacts" / "handoff-example.json"
        example.write_text(json.dumps(rehearsal(), indent=2, sort_keys=True) + "\n")
        example.with_name("handoff-event.json").write_text(
            json.dumps(rehearsal(event_check=True), indent=2, sort_keys=True) + "\n")
        (HERE / "contract.json").write_text(
            json.dumps(contract, indent=1, sort_keys=True) + "\n")
        (REPO / "server.json").write_text(
            json.dumps(derived_server_json(contract), indent=2) + "\n")
        focused = REPO / "registry" / "x402-payment-safety" / "server.json"
        focused.parent.mkdir(parents=True, exist_ok=True)
        focused.write_text(
            json.dumps(derived_payment_safety_server_json(contract), indent=2)
            + "\n"
        )
        recovery = REPO / "registry" / "x402-payment-recovery" / "server.json"
        recovery.parent.mkdir(parents=True, exist_ok=True)
        recovery.write_text(json.dumps(derived_recovery_server_json(contract), indent=2) + "\n")
        (REPO / "docs" / "INTERFACE.md").write_text(derived_interface_md(contract))
        print("wrote contract/contract.json, server.json, "
              "registry/x402-payment-{safety,recovery}/server.json, docs/INTERFACE.md")
    return contract


if __name__ == "__main__":
    main()
