"""Read-only eligibility for a protected decision. Never signs or authorizes."""
from __future__ import annotations

from collections import Counter
from typing import Any
from urllib.parse import urlsplit

from . import attribution, payments, protecteddecision as product, walletbinding

CONTRACT = "agent-guild/protected-value-preview/v1"
ROUTE = "/wallet-binding/protected-decision"
TIERS = ("micro", "low", "medium", "high")
EVENT = "protected_decision_preview"
MAX_BINDINGS = 512
OUTCOMES = {
    "eligible", "exact_wallet_not_bound_to_registered_agent",
    "required_capability_not_advertised", "risk_evidence_unavailable",
    "counterparty_endpoint_not_verified_reachable",
    "evidence_depth_below_protected_value_tier", "fee_exceeds_limit",
}


def discovery() -> dict:
    return {
        "method": "POST", "path": ROUTE + "/preview", "cost_credits": 0,
        "mcp": "guild_x402_protected_preview",
        "input": "Exact payment object, optional capability and required integer "
                 "max_fee_credits (0–10000000). One credit is 0.001 USDC.",
        "purpose": "Check a new or changed payee before buying a protected decision. "
                   "No proof or payment. Only eligible requests receive pricing.",
        "coverage": ROUTE + "/coverage",
    }


def _check(store, address, capability=None):
    # No signed status document, checkpoint publication, seller probe or payment.
    binding = store.active_wallet_binding(address, product.BASE_MAINNET)
    agent = (store.agent_by_did(binding["did"])
             if binding and (store.identity or {}).get("public_key")
             and walletbinding.verify_credential(store, binding) else None)
    if not agent:
        return None, ["exact_wallet_not_bound_to_registered_agent"], {}
    gaps = []
    if capability and capability not in (agent.get("capabilities") or []):
        gaps.append("required_capability_not_advertised")
    risk = store.risk_for(agent["id"])
    if not risk:
        gaps.append("risk_evidence_unavailable")
    committed = store.provenance_summary(agent["id"], refresh=False)
    routing, support = product.evidence_support(store, agent, risk, committed)
    if not routing.get("recommended_for_routing"):
        gaps.append("counterparty_endpoint_not_verified_reachable")
    return agent, gaps, support["tiers"]


def preview(store, body: dict[str, Any], *, transport: str,
            first_party: bool = False) -> dict:
    cap = body.get("max_fee_credits")
    if type(cap) is not int or not 0 <= cap <= product.DEFAULT_MAX_FEE_CREDITS:
        raise product.ProtectedDecisionRefused(
            "max_fee_credits must be an integer from 0 to 10000000")
    payment = body.get("payment")
    if (set(body) - {"payment", "capability", "max_fee_credits"}
            or not isinstance(payment, dict)
            or set(payment) != {"scheme", "network", "asset", "amount", "pay_to", "resource"}
            or any(not isinstance(v, str) or v.strip() != v for v in payment.values())
            or payment.get("scheme") != "exact"
            or not isinstance(body.get("capability"), (str, type(None)))):
        raise product.ProtectedDecisionRefused(
            "use payment with string fields, optional capability and max_fee_credits only")
    resource = payment["resource"]
    try:
        parts = urlsplit(resource)
        if (not parts.hostname or parts.port == 0 or "@" in parts.netloc
                or "\\" in resource or any(c.isspace() or ord(c) < 32 for c in resource)):
            raise ValueError
    except ValueError as exc:
        raise product.ProtectedDecisionRefused("invalid payment resource URL") from exc
    request = product.normalise_request({
        "payment": payment, "capability": body.get("capability")})
    payment = request["payment"]
    capability = request["capability"]
    quote = product._quote_normalized(request)
    tier = quote["protected_value_tier"]
    if quote["fee_credits"] > cap:
        gaps = ["fee_exceeds_limit"]
    else:
        with store.lock:
            agent, gaps, tiers = _check(store, payment["pay_to"], capability)
        if agent and not tiers.get(tier):
            gaps.append("evidence_depth_below_protected_value_tier")

    # Closed categories only. Do not log the target, amount, cap, resource,
    # agent, user agent or request hash. No preview is an offer impression.
    try:
        store.record_event(None, EVENT, transport=transport, surface=transport,
                           fp=first_party, tier=tier,
                           result=gaps[0] if gaps else "eligible")
    except Exception:
        pass  # Best-effort usage diagnostics must never change eligibility.
    return {
        "contract": CONTRACT, "cost_credits": 0, "payment": payment,
        "capability": capability, "max_fee_credits": cap,
        "required_value_tier": tier, "eligible": not gaps, "gaps": gaps,
        "pricing": None if gaps else quote,
        "purchase": None if gaps else {
            "method": "POST", "path": ROUTE, "terms": "GET " + ROUTE,
            "requires": "Independent spending authority and a fresh EIP-191 proof "
                        "from the EOA paying the x402 fee. Omit max_fee_credits.",
        },
        "limits": "Unsigned coverage only. The registered endpoint may differ from "
                  "the payment resource. No verdict or permission to spend. Evidence "
                  "can change. The signed decision can be a paid block.",
    }


def _inventory(store) -> dict:
    """Bound work and publish only counts. Never extrapolate a partial scan."""
    with store.lock:
        if len(store.wallet_bindings) > MAX_BINDINGS:
            return {"complete": False, "reason": "binding_scan_limit"}
        addresses = {c["address"] for c in store.wallet_bindings.values()
                     if c["network"] == product.BASE_MAINNET}
    registered = known = 0
    supported = dict.fromkeys(TIERS, 0)
    for address in addresses:
        with store.lock:
            agent, gaps, tiers = _check(store, address)
        if not agent:
            continue
        registered += 1
        if (attribution.is_guild_operated_agent(agent["id"], agent)
                or payments.effective_payer_attribution({"payer": address})
                == "verified_first_party_canary"
                or address.lower() == product.x402.MAINNET_TREASURY.lower()):
            known += 1
        elif not gaps:
            for tier in TIERS:
                supported[tier] += int(tiers.get(tier) is True)
    return {"complete": True, "active_registered_wallets": registered,
            "known_guild_wallets": known,
            "covered_wallets_excluding_known_guild": supported}


def coverage(store) -> dict:
    """Cheap supply check and aggregate preview requests, separate from revenue."""
    if product.BASE_MAINNET not in walletbinding.allowed_networks():
        inventory = {"complete": False, "reason": "unsupported_network"}
    else:
        inventory = _inventory(store)
    events, history = store.measurement_event_view(types=(EVENT,))
    counts = Counter((e["tier"], e["transport"], e["result"])
                     for e in events if e.get("type") == EVENT and not e.get("fp")
                     and e.get("tier") in TIERS and e.get("transport") in ("http", "mcp")
                     and e.get("result") in OUTCOMES)
    return {
        "contract": CONTRACT, "network": product.BASE_MAINNET,
        "inventory": inventory,
        "unclassified_previews": [
            {"tier": tier, "transport": transport, "result": result, "calls": n}
            for (tier, transport, result), n in sorted(counts.items())],
        "measurement_coverage": history,
        "limits": "Current evidence depth and routing only, before capability, "
                  "risk policy and budget. Unknown ownership remains. Calls include "
                  "retries and possible tests, grouped by first gap. For confirmed "
                  "fees see settled_product_activity in /billing/revenue.",
    }
