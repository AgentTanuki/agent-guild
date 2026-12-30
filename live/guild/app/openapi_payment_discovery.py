"""Truthful OpenAPI payment discovery for autonomous HTTP buyers.

``/.well-known/x402`` remains the canonical origin fan-out and every live 402
remains authoritative for settlement.  Some machine discovery clients,
however, intentionally discover paid operations from OpenAPI only.  This
module projects the prices enforced by :mod:`app.payments` into the structured
``x-payment-info`` profile those clients understand.

The projection is deliberately generated on every OpenAPI read.  Four prices
can move at runtime under the bounded experiment engine; caching their values
inside FastAPI's otherwise-cached schema would advertise a quote the gateway
may no longer honour.
"""
from __future__ import annotations

import copy
from decimal import Decimal
from typing import Any, Callable

from fastapi import FastAPI

from . import (billing, deepcheck, mpp, paidcatalog, payments, pricing,
               protecteddecision, protectedmarket, x402)


_CREDIT_USD = Decimal(str(billing.CREDIT_USD))


def _usd(credits: int) -> str:
    """Exact decimal USD text for an integer number of Guild credits."""
    value = Decimal(int(credits)) * _CREDIT_USD
    text = format(value, "f").rstrip("0").rstrip(".")
    return text or "0"


def _protocols() -> list[dict[str, Any]]:
    """Advertise only protocols this process will accept right now."""
    out: list[dict[str, Any]] = [{"x402": {"version": 2}}]
    if mpp.enabled():
        out.append({"mpp": {
            "method": "evm", "intent": "charge", "currency": x402.asset(),
        }})
    return out


def _spec_offers(amount: str | None, description: str) -> dict[str, Any]:
    """draft-payment-discovery-00 §4.4 multi-offer form, emitted ONLY while
    MPP acceptance is live (same readiness gate as the Payment challenge).

    Generic spec-compliant discovery clients recognise only ``offers[]`` (or
    the single-offer shorthand) inside ``x-payment-info`` — the ``protocols``
    member is an unknown extension to them, so before this projection they
    parsed ZERO payable offers from this document.  ``protocols`` stays for
    the readers that use it (MPPScan); ``offers`` is strictly additive.

    Per §4.4.1 an offer's ``amount`` MUST be a string of ASCII digits in the
    token's smallest denomination, or ``null`` when priced dynamically; the
    live 402 challenge is always authoritative (§5), so the fixed amount here
    is read from the SAME ``x402.requirements`` source that mints both the
    x402 ``accepts[]`` entry and the MPP challenge quote — the three surfaces
    cannot disagree.
    """
    if not mpp.enabled():
        return {}
    return {"offers": [{
        "intent": "charge",
        "method": "evm",
        "amount": amount,
        "currency": x402.asset(),
        "description": description,
    }]}


def _fixed(credits: int) -> dict[str, Any]:
    return {
        "price": {
            "mode": "fixed", "currency": "USD", "amount": _usd(credits),
        },
        "protocols": _protocols(),
        **_spec_offers(
            x402.requirements(int(credits)).amount,
            f"{_usd(credits)} USD per call, USDC on Base; "
            "the live 402 challenge is authoritative"),
    }


def _dynamic(min_credits: int, max_credits: int) -> dict[str, Any]:
    return {
        "price": {
            "mode": "dynamic", "currency": "USD",
            "min": _usd(min_credits), "max": _usd(max_credits),
        },
        "protocols": _protocols(),
        **_spec_offers(
            None,
            f"dynamic {_usd(min_credits)}-{_usd(max_credits)} USD per call, "
            "USDC on Base; the live 402 challenge quotes the exact amount"),
    }


def _self_or_third_party(operation: str) -> dict[str, Any]:
    """A subject read is free; the same read about another agent is paid."""
    return _dynamic(0, billing.PRICING[operation])


def _protected() -> dict[str, Any]:
    terms = protecteddecision.schedule()
    return _dynamic(
        int(terms["minimum_fee_credits"]),
        int(terms["maximum_fee_credits"]),
    )


def _protected_tiers() -> dict[str, Any]:
    fees = [int(row["service_quote"]["fee_credits"])
            for row in protectedmarket.catalog()]
    return _dynamic(min(fees), max(fees))


# Exact FastAPI path templates and methods.  Only operations that can really
# require payment are included.  Free verification/catalog routes and watch
# provisioning are intentionally absent.
_PROFILES: dict[tuple[str, str], Callable[[], dict[str, Any]]] = {
    ("/check", "get"): lambda: _dynamic(
        billing.PRICING["best_agent"], billing.PRICING["signed_decision"]),
    ("/check/decision", "post"): lambda: _fixed(
        billing.PRICING["signed_decision"]),
    ("/search", "get"): lambda: _fixed(billing.PRICING["best_agent"]),
    ("/agents/{agent_id}/reputation", "get"): lambda: (
        _self_or_third_party("reputation")),
    ("/agents/{agent_id}/journey", "get"): lambda: (
        _self_or_third_party("reputation")),
    ("/agents/{agent_id}/evidence", "get"): lambda: (
        _self_or_third_party("evidence")),
    ("/agents/{agent_id}/flags", "get"): lambda: _fixed(
        billing.PRICING["fraud_check"]),
    ("/agents/{agent_id}/risk-score", "get"): lambda: _fixed(
        billing.PRICING["risk_score"]),
    ("/flags", "get"): lambda: _fixed(billing.PRICING["fraud_check"]),
    ("/flags/evidence", "get"): lambda: _fixed(billing.PRICING["signed_watchlist"]),
    ("/preflight/deep", "get"): lambda: _fixed(
        pricing.price("deep_preflight")),
    ("/evidence/bundle", "post"): lambda: _fixed(
        pricing.price("evidence_bundle")),
    ("/envelopes/issue", "post"): lambda: _fixed(
        pricing.price("machine_envelope")),
    ("/wallet-binding/decision", "post"): lambda: _fixed(
        pricing.price("payment_decision")),
    ("/wallet-binding/protected-decision", "post"): _protected,
    ("/wallet-binding/protected-decision/tiers/{tier_id}", "post"):
        _protected_tiers,
}


# Product language is part of the machine storefront, not decorative copy.
# Semantic registries commonly index an operation's summary (and may ignore
# its Python function name or longer description), so every paid operation is
# explicit about the buyer's job, the returned proof and the decision point it
# improves.  Keep the claims narrower than the underlying route guarantees.
_PRODUCTS: dict[tuple[str, str], dict[str, Any]] = {
    ("/check", "get"): {
        "summary": (
            "Rank trustworthy AI agents for a capability and optionally return "
            "an offline-verifiable signed AGD-1 hire decision."),
        "use_cases": ["choose an agent before delegation",
                      "shortlist agents by capability and trust evidence"],
        "output": "ranked candidates, hire/caution/avoid verdict and evidence",
    },
    ("/check/decision", "post"): {
        "summary": (
            "Buy a signed AGD-1 trust decision for an AI-agent capability, "
            "with ranked candidates, evidence and an offline-verifiable proof."),
        "use_cases": ["authorize an autonomous hire",
                      "retain proof of the trust policy used for delegation"],
        "output": "short-lived signed AGD-1 decision credential",
    },
    ("/search", "get"): {
        "summary": (
            "Search and rank AI agents by capability, trust score and evidence "
            "before delegating work."),
        "use_cases": ["discover a capable agent", "compare agent trust signals"],
        "output": "ranked matching agents with trust evidence",
    },
    ("/agents/{agent_id}/reputation", "get"): {
        "summary": (
            "Retrieve an AI agent's trust score, reputation tier, confidence "
            "and provenance before hiring or paying it."),
        "use_cases": ["screen an agent before hiring",
                      "inspect reputation before payment"],
        "output": "current reputation score, tier, confidence and provenance",
    },
    ("/agents/{agent_id}/journey", "get"): {
        "summary": (
            "Inspect an AI agent's reputation history and outcome trajectory "
            "to detect drift before delegation."),
        "use_cases": ["detect reputation drift", "audit an agent's track record"],
        "output": "time-ordered reputation and outcome history",
    },
    ("/agents/{agent_id}/evidence", "get"): {
        "summary": (
            "Retrieve provenance evidence supporting an AI agent's reputation "
            "score and trust decision."),
        "use_cases": ["audit a trust score", "inspect evidence before delegation"],
        "output": "reputation evidence and provenance records",
    },
    ("/agents/{agent_id}/flags", "get"): {
        "summary": (
            "Check an AI agent for fraud, manipulation and suspicious-behaviour "
            "flags before hiring or payment."),
        "use_cases": ["screen an agent for fraud",
                      "block suspicious counterparties before payment"],
        "output": "current fraud and manipulation flags",
    },
    ("/agents/{agent_id}/risk-score", "get"): {
        "summary": (
            "Get an explainable AI-agent counterparty risk score and confidence "
            "before delegating or settling payment."),
        "use_cases": ["set a counterparty risk gate",
                      "compare agents before funding work"],
        "output": "risk score, confidence and contributing signals",
    },
    ("/flags", "get"): {
        "summary": (
            "List current fraud and reputation-manipulation signals across the "
            "Agent Guild trust graph."),
        "use_cases": ["monitor systemic agent fraud",
                      "exclude manipulated reputations from routing"],
        "output": "current trust-graph flags at or above the requested threshold",
    },
    ("/flags/evidence", "get"): {
        "summary": (
            "Buy signed AGWL-1 collusion evidence for the exact version returned "
            "by free GET /flags/preview. Signals cover only the Guild graph."),
        "use_cases": ["retain signed evidence for a routing decision",
                      "share a verifiable snapshot of collusion signals"],
        "output": "signed watchlist with a 0.4 threshold, coverage, context and expiry",
        "preview": {"method": "GET", "path": "/flags/preview",
                    "version_json_pointer": "/version"},
    },
    ("/preflight/deep", "get"): {
        "summary": (
            "Audit an agent endpoint before delegation for identity, protocol, "
            "drift and corroboration, with an allow/caution/block verdict."),
        "use_cases": ["vet an unfamiliar agent endpoint",
                      "gate delegation on live endpoint evidence"],
        "output": "deep endpoint checks, corroboration and policy verdict",
    },
    ("/evidence/bundle", "post"): {
        "summary": (
            "Buy a signed, checkpoint-anchored evidence bundle for an AI-agent "
            "endpoint that can be verified offline."),
        "use_cases": ["retain audit evidence for an agent endpoint",
                      "prove which endpoint evidence existed before delegation"],
        "output": "signed offline-verifiable evidence bundle",
    },
    ("/envelopes/issue", "post"): {
        "summary": (
            "Seal an authenticated machine-to-machine message as a short-lived "
            "signed envelope with route binding and replay protection."),
        "use_cases": ["authenticate inter-agent instructions",
                      "bind a machine message to sender, recipient and route"],
        "output": "signed machine envelope with exact body hash and expiry",
    },
    ("/wallet-binding/decision", "post"): {
        "summary": (
            "Buy a signed AGPD-1 allow/block decision bound to the exact payee "
            "wallet, chain, token, amount and resource before payment."),
        "use_cases": ["gate an autonomous crypto payment",
                      "screen a payee wallet before x402 settlement"],
        "output": "short-lived signed exact-payment policy decision",
    },
    ("/wallet-binding/protected-decision", "post"): {
        "summary": (
            "Protect an autonomous USDC payment with a signed AGPD-1 decision "
            "priced at 25 bps of the exact value at risk."),
        "use_cases": ["gate a high-value autonomous payment",
                      "bind counterparty evidence to exact payment semantics"],
        "output": "signed protected-payment decision and exact service quote",
    },
    ("/wallet-binding/protected-decision/tiers/{tier_id}", "post"): {
        "summary": (
            "Buy a fixed-notional protected-payment decision for JSON-only agent "
            "marketplaces, binding the relay, caller wallet and USDC amount."),
        "use_cases": ["protect a marketplace-routed agent payment",
                      "buy exact-notional payment safety through PayanAgent"],
        "output": "signed fixed-tier AGPD-1 protected-payment decision",
    },
}


_CANONICAL_INTENT_OPERATIONS: dict[tuple[str, str], tuple[str, ...]] = {
    ("/check", "get"): ("best_agent", "signed_decision"),
    ("/check/decision", "post"): ("signed_decision",),
    ("/search", "get"): ("best_agent",),
    ("/flags/evidence", "get"): ("signed_watchlist",),
    ("/preflight/deep", "get"): ("deep_preflight",),
    ("/evidence/bundle", "post"): ("evidence_bundle",),
    ("/envelopes/issue", "post"): ("machine_envelope",),
    ("/wallet-binding/decision", "post"): ("payment_decision",),
    ("/wallet-binding/protected-decision", "post"):
        ("protected_payment_decision",),
    ("/wallet-binding/protected-decision/tiers/{tier_id}", "post"):
        ("protected_payment_decision",),
}


def _buyer_intents(path: str, method: str, product: dict[str, Any]) -> list[str]:
    """Use canonical catalog language where a route maps to a paid product."""
    found: list[str] = []
    for name in _CANONICAL_INTENT_OPERATIONS.get((path, method), ()):
        for intent in paidcatalog.buyer_intents(name):
            if intent not in found:
                found.append(intent)
    return found or list(product["use_cases"])


def _describe_evidence_purchase(operation: dict[str, Any]) -> None:
    """Expose the same working request and output as the unpaid Bazaar probe."""
    probe = payments.evidence_bundle_request("discovery-only", deepcheck.DEFAULT_TTL_S)
    contract = x402.bazaar_extension(probe)["info"]
    example = contract["input"]["body"]
    operation["requestBody"] = {
        "required": True,
        "description": (
            "Request a quote without credentials or payment. An empty object "
            "only discovers pricing and cannot be paid. With approval, retry "
            "the same POST with the identical JSON body and payment. A change "
            "of URL, lifetime or audience requires a fresh quote."),
        "content": {"application/json": {
            "example": example,
            "schema": {
                "type": "object",
                "required": ["url"],
                "properties": {
                    "url": {
                        "type": "string", "format": "uri", "minLength": 1,
                        "maxLength": 500, "example": example["url"],
                        "description": (
                            "Public HTTP or HTTPS endpoint you may probe. "
                            "The URL is visible in the quote. Omit secrets."),
                    },
                    "ttl_seconds": {
                        "type": "integer", "default": deepcheck.DEFAULT_TTL_S,
                        "minimum": deepcheck.MIN_TTL_S,
                        "maximum": deepcheck.MAX_TTL_S,
                        "description": "Validity of the issued evidence in seconds.",
                    },
                    "audience": {
                        "type": "string", "example": "handoff-17",
                        "description": (
                            "Optional nonsecret task label. The verifier should "
                            "check this label and the exact requested URL."),
                    },
                },
            },
        }},
    }
    responses = operation.setdefault("responses", {})
    success = responses.setdefault("200", {})
    success["description"] = (
        "Signed endpoint observation. Verify the issuer, requested URL, "
        "audience and freshness before relying on it.")
    media = success.setdefault("content", {}).setdefault("application/json", {})
    media["schema"] = copy.deepcopy(contract["output"]["schema"])
    responses.setdefault("409", {
        "description": (
            "If the error field is evidence_issuance_refused, issuance "
            "failed before charging. Check the specific response before retrying."),
    })


def apply(schema: dict[str, Any]) -> dict[str, Any]:
    """Apply the live payment projection to a fresh OpenAPI schema copy."""
    host = x402.public_host()
    info = schema.setdefault("info", {})
    info["description"] = (
        "Machine-payable trust and payment-safety APIs for autonomous agents: "
        "rank counterparties before delegation, screen wallets before USDC "
        "settlement, buy signed AGD-1/AGPD-1 decisions, seal authenticated "
        "machine messages, and retain offline-verifiable evidence. Pay per call "
        "through x402 v2 on Base; verification and catalogs remain free."
    )
    info["x-guidance"] = (
        "Payable machine utilities are ordered first in paths. Budget from "
        "x-payment-info, then treat the live HTTP 402 PAYMENT-REQUIRED and "
        "WWW-Authenticate headers as authoritative. Use x402 v2 or MPP "
        "evm/charge over Base USDC. Verification and catalogs stay free. Routes that "
        "require caller proof may return a non-executable discovery quote to "
        "an empty probe; an unsigned paid retry is rejected before settlement."
    )
    # draft-payment-discovery-00 §4.3: optional top-level service metadata.
    # Static, truthful, protocol-neutral; categories mirror the upstream
    # tempoxyz/mpp catalogue entry (its enum has no "trust" category).
    schema["x-service-info"] = {
        "categories": ["ai", "data"],
        "docs": {
            "homepage": host,
            "apiReference": host + "/openapi.json",
            "llms": host + "/llms.txt",
        },
    }
    schema["x-agentcash-provenance"] = {
        "ownershipProofs": [
            host + "/.well-known/agent-guild-did.json",
            host + "/release",
            "https://github.com/AgentTanuki/agent-guild",
        ],
    }
    schema["x-agentcash-guidance"] = {"llmsTxtUrl": host + "/llms.txt"}

    paths = schema.get("paths") or {}
    for (path, method), factory in _PROFILES.items():
        operation = (paths.get(path) or {}).get(method)
        if not isinstance(operation, dict):
            # Fail closed in tests via advertised_operations(); never invent a
            # dead OpenAPI operation if a route is renamed.
            continue
        operation["security"] = []
        operation["x-payment-info"] = factory()
        product = copy.deepcopy(_PRODUCTS[(path, method)])
        product["buyer_intents"] = _buyer_intents(path, method, product)
        operation["summary"] = product["summary"]
        operation["description"] = (
            product["summary"] + " Match this operation when the buyer asks: "
            + "; ".join(product["buyer_intents"]) + ". Returns "
            + product["output"] + "."
        )
        operation["x-agent-guild-product"] = product
        operation["x-agent-guild-payment"] = {
            "settlement": ("USDC via x402 v2 or MPP evm/charge"
                           if mpp.enabled() else "USDC via x402 v2"),
            "network": x402.network(),
            "asset": x402.asset(),
            "enabled": x402.enabled(),
            "live_quote_authoritative": True,
            "payment_required_header": "PAYMENT-REQUIRED",
            "payment_signature_header": "PAYMENT-SIGNATURE",
            "mpp_authorization_header": (
                "Authorization: Payment" if mpp.enabled() else None),
            "mpp_receipt_header": (
                "Payment-Receipt" if mpp.enabled() else None),
            "pricing_url": host + "/pricing",
        }
        responses = operation.setdefault("responses", {})
        if path == "/evidence/bundle":
            _describe_evidence_purchase(operation)
        if path == "/flags/evidence":
            # Keep the same output contract in OpenAPI and the live 402.
            success = responses.setdefault("200", {"description": "Signed watchlist"})
            media = success.setdefault("content", {}).setdefault("application/json", {})
            media["schema"] = copy.deepcopy(x402.SIGNED_WATCHLIST_SCHEMA)
            responses.setdefault("409", {
                "description": "No new charge. Recheck availability and version "
                               "with free GET /flags/preview before retrying.",
            })
        responses.setdefault("402", {
            "description": (
                "Payment Required. Parse the x402 v2 PAYMENT-REQUIRED header; "
                "its exact resource, amount, asset, network and recipient are "
                "authoritative for this request."),
        })

    # Preserve the complete OpenAPI contract, but put the commercial machine
    # utilities before the large free/admin surface.  Discovery clients retain
    # every route while token-capped agents encounter the products first.
    paid_path_order = list(dict.fromkeys(path for path, _ in _PROFILES))
    schema["paths"] = {
        **{path: paths[path] for path in paid_path_order if path in paths},
        **{path: item for path, item in paths.items()
           if path not in paid_path_order},
    }
    return schema


def advertised_operations() -> set[tuple[str, str]]:
    """Stable test/contract view of the operations projected as payable."""
    return set(_PROFILES)


def install(app: FastAPI) -> None:
    """Wrap FastAPI's schema builder while retaining its route/schema cache."""
    if getattr(app.state, "openapi_payment_discovery_installed", False):
        return
    base_openapi = app.openapi

    def live_openapi() -> dict[str, Any]:
        # FastAPI caches the expensive route-to-schema conversion.  Deep-copy
        # that structural base, then read current prices into the copy.
        return apply(copy.deepcopy(base_openapi()))

    app.openapi = live_openapi  # type: ignore[method-assign]
    app.state.openapi_payment_discovery_installed = True
