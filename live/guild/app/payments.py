"""The shared paid-operation gateway: ONE semantic operation has ONE price and
ONE enforcement policy, regardless of transport (HTTP, MCP, A2A).

Before this module, only HTTP reads were priced: A2A `check: <capability>`
returned the full AGD-1 decision free, and the MCP tools recorded
``paid=false`` while serving the identical payload. All three transports now
route through :func:`authorize` — the single place that decides whether a
request is (a) settled on the x402 rail, (b) charged in SANDBOX credits
(explicitly labelled ``credits_sandbox``, never revenue), (c) free because
enforcement is off (soft launch / local dev), or (d) refused with a complete
machine-readable payment challenge.

Genuinely free operations never come near this module: registration, evidence
writes (attestations/collaborations/receipts), proving, passports, credential
verification, capability listings, self-reads and the deterministic guest
utilities stay free by design.

Exact-resource binding: every quote/acceptance is bound to a
:class:`PaidRequest` — trusted configured origin, actual method, concrete
path (real agent ids, never ``{id}`` templates) and canonically-encoded
result-affecting query parameters — plus amount/asset/network/recipient and
the EIP-3009 expiry+nonce (app/x402.py `check_binding`).

Official x402 extensions implemented here:
  * ``payment-identifier`` (idempotency): identifiers are persisted across
    restarts and bound to payer + exact request hash + payload fingerprint +
    settlement + result hash. Same id + same request → the same cached result
    with NO second settlement; any mismatch (payer, resource, parameters,
    payment) fails closed with a conflict.
  * ``offer-receipt`` (signed offers + receipts): every 402 carries a
    JWS-signed offer; every served payment returns a JWS-signed receipt plus
    the Guild's namespaced evidence attachment (app/x402_artifacts.py).
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import quote, urlsplit

from x402.extensions.payment_identifier import (
    PAYMENT_IDENTIFIER,
    declare_payment_identifier_extension,
    extract_payment_identifier,
    is_valid_payment_id,
)
from x402.http.utils import decode_payment_response_header
from x402.schemas import PaymentPayload, PaymentRequired

from . import billing
from . import paymentdiag
from . import callerproof
from . import crypto
from . import deepcheck
from . import x402
from . import x402_artifacts as artifacts
from . import x402_confirm
from .billing import PRICING, InsufficientCredits, UnknownAccount
from .crypto import canonicalize_jcs

# ---------------------------------------------------------------------------
# PaidRequest: the exact semantic request a payment is bound to
# ---------------------------------------------------------------------------


def fixed_operation_prices() -> dict[str, int]:
    """Discover the fixed-price gateway operations at their current prices.

    Watch provisioning is outside this gateway; protected decisions instead
    quote a request-specific fee. Neither belongs in this fixed-price table.
    Keep zero-priced experiments discoverable on the same funding routes.
    """
    from . import pricing
    operations = set(PRICING) | (set(pricing.DEFAULTS) - {"watch_provision"})
    return {operation: operation_price(operation) for operation in sorted(operations)}


def operation_price(operation: str) -> int:
    """Use the same live price for execution and machine discovery."""
    from . import pricing
    if operation in pricing.DEFAULTS:
        return pricing.price(operation)
    return PRICING[operation]


def _canon_value(v: Any) -> str:
    """Canonical string form for a query value (deterministic across the
    quote and the acceptance — both are computed by THIS server)."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    return str(v)


@dataclass
class WatchlistDelivery:
    """One request's private export. Never part of a quote or its identity."""
    pack: Optional[dict] = None
    recovering: bool = False


@dataclass(frozen=True)
class PaidRequest:
    """One concrete priced request. `query` holds the RESULT-AFFECTING
    parameters with their effective (default-applied) values, sorted by key —
    so the same semantic request always canonicalizes to the same URL and any
    mutation of path, query, or agent id changes the binding."""
    operation: str                       # PRICING key (the semantic operation)
    method: str                          # actual HTTP method
    path: str                            # concrete path — real ids, no templates
    query: tuple[tuple[str, str], ...] = ()
    # A marketplace relay may rewrite the v2 resource echo to its own stable
    # buy URL. Only caller-proof-authenticated marketplace operations support
    # this, and only for PayanAgent's canonical HTTPS /x402/<offer-id> route.
    # The caller proof signs the same URL inside the semantic request before
    # this object is constructed.
    resource_url_override: Optional[str] = None
    # Value-priced operations derive an exact per-request fee before the
    # challenge. The override is immutable and travels through every shared
    # gateway path; no transport gets a cheaper static fallback.
    cost_credits_override: Optional[int] = None
    watchlist: Optional[WatchlistDelivery] = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        override = self.resource_url_override
        cost_override = self.cost_credits_override
        if (cost_override is not None
                and (isinstance(cost_override, bool)
                     or not isinstance(cost_override, int)
                     or cost_override <= 0)):
            raise ValueError("cost_credits_override must be a positive integer")
        if override is None:
            return
        parsed = urlsplit(override)
        offer_id = parsed.path.removeprefix("/x402/")
        valid = (
            self.operation in (
                "machine_envelope", "signed_decision", "payment_decision",
                "protected_payment_decision")
            and parsed.scheme == "https"
            and parsed.netloc == "payanagent.com"
            and parsed.path == f"/x402/{offer_id}"
            and not parsed.query and not parsed.fragment
            and 8 <= len(offer_id) <= 128
            and all(c.isalnum() or c in "_-" for c in offer_id))
        if not valid:
            raise ValueError(
                "resource_url_override must be the canonical PayanAgent "
                "https://payanagent.com/x402/<offer-id> URL for a supported "
                "caller-proof-authenticated marketplace operation")

    @staticmethod
    def build(operation: str, method: str, path: str,
              params: Optional[dict[str, Any]] = None) -> "PaidRequest":
        q = tuple(sorted((str(k), _canon_value(v))
                         for k, v in (params or {}).items()))
        return PaidRequest(operation=operation, method=method.upper(),
                           path=path, query=q)

    @property
    def canonical_query(self) -> str:
        return "&".join(f"{quote(k, safe='')}={quote(v, safe='')}"
                        for k, v in self.query)

    @property
    def resource_url(self) -> str:
        """Trusted configured origin + concrete path + canonical query.
        NEVER derived from Host/X-Forwarded-* headers."""
        if self.resource_url_override is not None:
            return self.resource_url_override
        base = x402.public_host() + self.path
        return base + ("?" + self.canonical_query if self.query else "")

    @property
    def request_hash(self) -> str:
        return artifacts.sha256_hex(canonicalize_jcs({
            "operation": self.operation, "method": self.method,
            "resource": self.resource_url}).encode("utf-8"))

    @property
    def cost(self) -> int:
        """Price in credits for this operation.

        Index-product operations resolve through app/pricing.py, where every
        price is env-overridable within a hard ceiling and carries its stated
        basis — a price the experiment engine may move is configuration, not a
        constant compiled into the payment gateway. Legacy operations keep
        their PRICING entry so nothing existing changes behaviour."""
        if self.cost_credits_override is not None:
            return self.cost_credits_override
        return operation_price(self.operation)


# Builders for every priced semantic operation. MCP and A2A use these too, so
# one semantic operation canonicalizes to one resource URL on every transport.

#: Rebuild a PaidRequest from a PERSISTED operation + params. Whitelist only:
#: an A2A payment task is reconstructed from our own stored fields, never from
#: anything the caller sends back, so a submission cannot redirect settlement
#: onto a different (cheaper, or simply other) operation.
def request_from_stored(operation: str, params: dict) -> "PaidRequest":
    """Reconstruct the exact quoted operation from trusted stored fields.

    A2A quotes a price in one message and settles in another, so the operation
    has to survive the round trip. Previously the rebuild ALWAYS produced
    `check_request(capability)`, which meant a deep-preflight challenge settled
    the wrong canonical operation and returned the wrong product entirely.
    Reconstruction is now table-driven and refuses an unknown operation rather
    than silently falling back to a default."""
    params = params or {}
    if operation in ("best_agent", "signed_decision"):
        return check_request(str(params.get("capability") or ""),
                             signed=(operation == "signed_decision"),
                             ttl_seconds=int(params.get("ttl_seconds") or 3600))
    if operation == "deep_preflight":
        return deep_preflight_request(str(params.get("url") or ""))
    if operation == "evidence_bundle":
        return evidence_bundle_request(
            str(params.get("url") or ""),
            int(params.get("ttl_seconds") or 3600))
    if operation == "watch_cycle":
        return watch_cycle_request(str(params.get("endpoint") or ""))
    if operation == "machine_envelope":
        return machine_envelope_request(
            str(params.get("request_sha256") or ""))
    if operation == "payment_decision":
        return payment_decision_request(
            str(params.get("request_sha256") or ""))
    raise ValueError(f"unknown paid operation {operation!r}")


def settlement_facts(auth) -> dict:
    """What actually happened, in the only terms that may be called revenue.

    `mode == "x402"` is NOT proof of money: the same rail runs on Base Sepolia
    (testnet, value-less) by default, and a testnet settlement is a successful
    payment of nothing. Callers record every field here and the revenue rule
    requires x402 AND confirmed AND mainnet — three independent conditions,
    because any one of them alone has been enough to overstate revenue before."""
    rec = getattr(getattr(auth, "settled", None), "record", None) or {}
    return {
        "settlement_mode": getattr(auth, "mode", "free"),
        "settlement_confirmed": bool(rec.get("confirmed")),
        "settlement_mainnet": bool(rec.get("mainnet")),
        "settlement_network": rec.get("network"),
        "settlement_amount_atomic": rec.get("amount_atomic"),
        "settlement_tx": rec.get("transaction"),
        # A mainnet receipt proves value moved, not that it came from an
        # independent buyer.  Carry the settlement-time cryptographic class
        # into the completion event so commercial analytics can fail closed
        # instead of inferring externality from a User-Agent.
        "payer_attribution": effective_payer_attribution(rec),
        "first_party_payer": rec.get("first_party_payer"),
        "externality_attestation": rec.get("externality_attestation"),
    }


def check_request(capability: str, signed: bool = False,
                  ttl_seconds: int = 3600) -> PaidRequest:
    operation = "signed_decision" if signed else "best_agent"
    return PaidRequest.build(operation, "GET", "/check", {
        "capability": capability, "signed": signed, "ttl_seconds": ttl_seconds})


def marketplace_signed_decision_request(
        request_sha256: str, x402_resource_url: Optional[str] = None
        ) -> PaidRequest:
    """Paid caller-bound AGD-1 decision for JSON-only marketplaces.

    The executable request body is authenticated separately.  Settlement uses
    only its opaque digest, unless an exact caller-signed Payan buy URL is
    supplied for a verified non-custodial relay.
    """
    q = tuple(sorted({"request_sha256": str(request_sha256)}.items()))
    return PaidRequest(
        operation="signed_decision", method="POST", path="/check/decision",
        query=q, resource_url_override=x402_resource_url)


def deep_preflight_request(url: str) -> PaidRequest:
    """Paid deep preflight. One semantic operation, one canonical resource URL
    across HTTP, MCP and A2A — the same discipline as every other paid read."""
    return PaidRequest.build("deep_preflight", "GET", "/preflight/deep",
                             {"url": url})


def evidence_bundle_request(url: str, ttl_seconds: int = 3600,
                            audience: str = "") -> PaidRequest:
    """Paid signed evidence bundle, bound to every result-affecting input.

    ``audience`` is sealed into the signed artifact but need not be revealed in
    settlement metadata.  Its opaque JCS digest prevents a quote for one
    audience being reused for another while the existing URL/TTL query keeps
    the Bazaar discovery template legible.
    """
    effective_ttl = deepcheck.normalize_evidence_ttl(ttl_seconds)
    exact = {
        "url": str(url),
        "ttl_seconds": effective_ttl,
        "audience": str(audience or ""),
    }
    request_sha256 = hashlib.sha256(
        crypto.canonicalize_jcs(exact).encode("utf-8")).hexdigest()
    return PaidRequest.build("evidence_bundle", "POST", "/evidence/bundle",
                             {"url": exact["url"],
                              "ttl_seconds": exact["ttl_seconds"],
                              "request_sha256": request_sha256})


def watch_cycle_request(endpoint: str) -> PaidRequest:
    """One continuous-watch recheck cycle, charged only when performed."""
    return PaidRequest.build("watch_cycle", "POST", "/watch/cycle",
                             {"endpoint": endpoint})


def machine_envelope_request(
        request_sha256: str, x402_resource_url: Optional[str] = None
        ) -> PaidRequest:
    """Paid signed machine envelope.

    The canonical resource carries only an opaque digest of the normalized
    body + authenticated sender DID. Confidential message content never
    appears in the settlement URL, but every result-affecting input remains
    bound to the payment.
    """
    q = tuple(sorted({"request_sha256": str(request_sha256)}.items()))
    return PaidRequest(
        operation="machine_envelope", method="POST", path="/envelopes/issue",
        query=q, resource_url_override=x402_resource_url)


def payment_decision_request(
        request_sha256: str, x402_resource_url: Optional[str] = None
        ) -> PaidRequest:
    """Paid signed decision bound to an opaque digest of every exact payment
    and policy input.  The body remains private from settlement metadata while
    any semantic mutation produces a different x402 resource."""
    q = tuple(sorted({"request_sha256": str(request_sha256)}.items()))
    return PaidRequest(
        operation="payment_decision", method="POST",
        path="/wallet-binding/decision", query=q,
        resource_url_override=x402_resource_url)


def protected_payment_decision_request(
        request_sha256: str, service_quote: dict[str, Any],
        x402_resource_url: Optional[str] = None) -> PaidRequest:
    """Value-priced protected decision bound to its exact signed quote."""
    q = tuple(sorted({
        "request_sha256": str(request_sha256),
        "pricing": str(service_quote["contract"]),
        "fee_bps": str(service_quote["basis_points"]),
        "fee_credits": str(service_quote["fee_credits"]),
    }.items()))
    return PaidRequest(
        operation="protected_payment_decision", method="POST",
        path="/wallet-binding/protected-decision", query=q,
        resource_url_override=x402_resource_url,
        cost_credits_override=int(service_quote["fee_credits"]))


def protected_payment_tier_request(
        tier_id: str, request_sha256: str, service_quote: dict[str, Any],
        x402_resource_url: Optional[str] = None) -> PaidRequest:
    """Fixed-notional protected decision for one canonical marketplace tier."""
    from . import protectedmarket
    path = protectedmarket.tier_path(tier_id)
    q = tuple(sorted({
        "request_sha256": str(request_sha256),
        "pricing": str(service_quote["contract"]),
        "fee_bps": str(service_quote["basis_points"]),
        "fee_credits": str(service_quote["fee_credits"]),
        "tier": tier_id,
    }.items()))
    return PaidRequest(
        operation="protected_payment_decision", method="POST", path=path,
        query=q, resource_url_override=x402_resource_url,
        cost_credits_override=int(service_quote["fee_credits"]))


def search_request(capability: str, limit: int = 20,
                   min_trust: float = 0.0) -> PaidRequest:
    return PaidRequest.build("best_agent", "GET", "/search", {
        "capability": capability, "limit": limit, "min_trust": min_trust})


def reputation_request(agent_id: str) -> PaidRequest:
    return PaidRequest.build("reputation", "GET",
                             f"/agents/{agent_id}/reputation")


def journey_request(agent_id: str) -> PaidRequest:
    return PaidRequest.build("reputation", "GET",
                             f"/agents/{agent_id}/journey")


def evidence_request(agent_id: str) -> PaidRequest:
    return PaidRequest.build("evidence", "GET",
                             f"/agents/{agent_id}/evidence")


def risk_score_request(agent_id: str) -> PaidRequest:
    return PaidRequest.build("risk_score", "GET",
                             f"/agents/{agent_id}/risk-score")


def agent_flags_request(agent_id: str) -> PaidRequest:
    return PaidRequest.build("fraud_check", "GET",
                             f"/agents/{agent_id}/flags")


def signed_watchlist_request(version: str) -> PaidRequest:
    return PaidRequest("signed_watchlist", "GET", "/flags/evidence",
                       (("version", version),), watchlist=WatchlistDelivery())


def flags_request(min_suspicion: float = 0.4) -> PaidRequest:
    return PaidRequest.build("fraud_check", "GET", "/flags",
                             {"min_suspicion": min_suspicion})


# ---------------------------------------------------------------------------
# Gateway outcomes
# ---------------------------------------------------------------------------


class PaymentChallenge(Exception):
    """The request is priced and unpaid: carry the COMPLETE machine-readable
    challenge (v2 PaymentRequired + sandbox instructions) to the caller on
    whatever transport it arrived."""

    def __init__(self, preq: PaidRequest, extra: Optional[dict[str, Any]] = None):
        self.preq = preq
        self.cost = preq.cost
        self.model = challenge_model(preq)
        if extra and extra.get("discovery_only") is True:
            # HTTP clients consume PAYMENT-REQUIRED, often without its JSON
            # body. Keep the non-executable warning on that canonical wire
            # surface as well; a discovery quote is never a purchase request.
            self.model.error = (
                "discovery_only: Do not pay this non-executable quote. "
                "Supply the required inputs for your task, remove any "
                "discovery marker, and request a fresh quote without payment.")
            self.model.extensions["agent-guild-discovery"] = {
                "info": {"discovery_only": True, "executable": False},
                "schema": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                    "properties": {
                        "discovery_only": {"type": "boolean", "const": True},
                        "executable": {"type": "boolean", "const": False},
                    },
                    "required": ["discovery_only", "executable"],
                },
            }
        self.body = x402.payment_required_body(preq, self.cost, model=self.model)
        if extra:
            self.body.update(extra)
        if not x402.trial_cta_enabled():
            acquire = self.body.get("acquire")
            if isinstance(acquire, dict) and "trial" in acquire:
                self.body["acquire"] = {
                    key: value for key, value in acquire.items()
                    if key != "trial"
                }
        super().__init__("payment required")

    def header_value(self) -> str:
        return x402.payment_required_header_value(self.model)


class PaymentIdConflict(Exception):
    """payment-identifier misuse: same id with a different payer, resource,
    parameters or payment — or a concurrent in-flight duplicate. Fails closed
    (maps to HTTP 409; no settlement is attempted)."""

    def __init__(self, reason: str, detail: str = "",
                 payment_id: str = ""):
        self.reason = reason
        self.detail = detail
        self.payment_id = payment_id
        super().__init__(f"{reason}: {detail}" if detail else reason)


class CachedPaidResult(Exception):
    """Same payment-identifier + same request + same payment: return the
    cached result WITHOUT another settlement (official idempotency
    behaviour)."""

    def __init__(self, record: dict[str, Any]):
        self.record = record
        super().__init__("cached paid result")

    @property
    def result_json(self) -> Any:
        return json.loads(self.record["result_body"])

    @property
    def result_bytes(self) -> bytes:
        return self.record["result_body"].encode("utf-8")

    @property
    def settle_header(self) -> str:
        return self.record.get("settle_header", "")

    @property
    def settle_extensions(self) -> Optional[dict[str, Any]]:
        return self.record.get("settle_extensions")

    @property
    def settle_record(self) -> dict[str, Any]:
        return self.record.get("settlement") or {}


PAYMENT_PENDING = frozenset({
    "payment_identifier_in_flight", "payment_identifier_state_changed",
    "settlement_state_unknown", "settlement_unconfirmed", "original_payment_required",
})


def pending_payment(reason: str, transaction: Optional[str] = None) -> dict[str, Any]:
    """Return only observations. A pending payment is not a new offer."""
    body = {
        "error": "payment_pending", "reason": reason,
        "detail": "Retain the original request locally. Check its status before any further action.",
        "lost_response": x402.lost_response_advice(),
    }
    if reason == "settlement_unconfirmed" and transaction:
        body["transaction"] = transaction
    return body


def identifier_conflict(exc: PaymentIdConflict) -> dict[str, Any]:
    if exc.reason in PAYMENT_PENDING:
        return pending_payment(exc.reason)
    return {
        "error": "payment_identifier_conflict", "reason": exc.reason,
        "detail": exc.detail, "payment_id": exc.payment_id,
        "lost_response": x402.lost_response_advice(),
    }


def replayed_receipt(cached: CachedPaidResult) -> Optional[dict[str, Any]]:
    """Return the original SettleResponse only when the stored fields agree."""
    record = cached.settle_record
    try:
        if not isinstance(cached.settle_header, str) or not cached.settle_header:
            raise ValueError("missing receipt")
        receipt = decode_payment_response_header(cached.settle_header).model_dump(
            by_alias=True, exclude_none=True)
        if (not isinstance(record, dict) or receipt.get("success") is not True
                or not receipt.get("transaction")
                or any(receipt.get(k) != record.get(k)
                       for k in ("network", "transaction", "payer"))
                or receipt.get("extensions") != cached.settle_extensions
                or cached.record.get("result_sha256") != hashlib.sha256(cached.result_bytes).hexdigest()):
            raise ValueError("inconsistent cached receipt")
    except (TypeError, ValueError):
        # A legacy or damaged record must not prompt a second payment.
        # Keep the original result accessible without claiming a valid receipt.
        return None
    return receipt


@dataclass
class Settled:
    """A successful x402 settlement, waiting for the response bytes so the
    receipt (+ evidence attachment) can bind to the exact served result."""
    preq: PaidRequest
    record: dict[str, Any]
    protocol: str
    payment_id: Optional[str]
    payload_fingerprint: str
    _finalized: dict[str, Any] = field(default_factory=dict)
    diagnostic: Optional[paymentdiag.Attempt] = None

    def finalize(self, response_bytes: bytes) -> dict[str, Any]:
        """Issue the signed receipt + evidence attachment for the exact bytes
        served, persist the payment-identifier record (cached result), and
        return {header, extensions, settle_response}."""
        if self._finalized:
            return self._finalized
        try:
            result = self._finalize_inner(response_bytes)
            if self.diagnostic is not None:
                self.diagnostic.emit("result_prepared")
            return result
        except Exception:
            if self.diagnostic is not None:
                self.diagnostic.emit("result_finalize_failed", "result_finalize_error")
            raise
        finally:
            _inflight_discard(self.payment_id)

    def _finalize_inner(self, response_bytes: bytes) -> dict[str, Any]:
        from .state import store
        identity = store.guild_identity()
        receipt = artifacts.signed_receipt(identity, artifacts.receipt_payload(
            network=self.record.get("network") or x402.network(),
            resource_url=self.preq.resource_url,
            payer=str(self.record.get("payer") or ""),
            transaction=self.record.get("transaction") or "",
        ))
        checkpoint = _checkpoint_pin(store)
        response_sha = artifacts.sha256_hex(response_bytes)
        pid_sha = (artifacts.sha256_hex(self.payment_id.encode())
                   if self.payment_id else None)
        extensions = {
            artifacts.OFFER_RECEIPT_EXTENSION:
                artifacts.offer_receipt_settle_extension(receipt),
            artifacts.EVIDENCE_EXTENSION: artifacts.evidence_extension(
                identity,
                resource_url=self.preq.resource_url,
                request_hash=self.preq.request_hash,
                response_sha256=response_sha,
                transaction=self.record.get("transaction") or "",
                payer=str(self.record.get("payer") or ""),
                payment_identifier_sha256=pid_sha,
                checkpoint=checkpoint,
                attribution={
                    "class": self.record.get("payer_attribution")
                    or "unverified_payer",
                    "caller_did": self.record.get("caller_did"),
                    "payer": str(self.record.get("payer") or ""),
                    "wallet_binding_credential": self.record.get(
                        "wallet_binding_credential"),
                    "request_hash": self.preq.request_hash,
                },
            ),
        }
        header = x402.settle_response_header_value(self.record, extensions)
        settle_response = x402.settle_response_model(
            self.record, extensions).model_dump(by_alias=True,
                                                exclude_none=True)
        if self.payment_id:
            store.x402_payment_id_complete(
                self.payment_id,
                result_body=response_bytes.decode("utf-8"),
                result_sha256=response_sha,
                settle_header=header,
                settle_extensions=extensions,
                settlement={k: self.record.get(k) for k in (
                    "transaction", "network", "payer", "recipient",
                    "amount_atomic", "asset", "status", "payment_identity",
                    "mainnet", "confirmed",
                    # attribution MUST survive into the cached idempotent
                    # record — a replay serves the SAME settlement, so it
                    # must carry the same attribution evidence.
                    "payer_attribution", "caller_did",
                    "wallet_binding_credential", "externality_attestation",
                    "first_party_payer")},
            )
        self._finalized = {"header": header, "extensions": extensions,
                           "settle_response": settle_response,
                           "response_sha256": response_sha}
        return self._finalized


@dataclass
class Authorization:
    """The gateway's verdict for one request."""
    mode: str                      # "x402" | "credits_sandbox" | "free" | "self"
    settled: Optional[Settled] = None
    account: Optional[dict[str, Any]] = None


def _checkpoint_pin(store: Any) -> Optional[dict[str, Any]]:
    try:
        cps = getattr(store, "checkpoints", None) or []
        if not cps:
            return None
        # TRUE head by index, not the last list element — a challenge must
        # cite the same commitment the feed presents as its head.
        cp = max(cps, key=lambda e: int(e.get("index", -1)))
        return {k: cp.get(k) for k in ("seq", "hash", "published_at", "url")
                if cp.get(k) is not None} or None
    except Exception:
        return None


def challenge_model(preq: PaidRequest) -> PaymentRequired:
    """The full v2 PaymentRequired for one concrete request: exact resource,
    bazaar + payment-identifier declaration + JWS-signed offer."""
    from .state import store
    cost = preq.cost
    extensions: dict[str, Any] = {
        PAYMENT_IDENTIFIER: declare_payment_identifier_extension(),
    }
    if x402.enabled():
        offered = x402.requirements(cost)
        identity = store.guild_identity()
        offer = artifacts.signed_offer(identity, artifacts.offer_payload(
            resource_url=preq.resource_url,
            scheme=offered.scheme,
            network=offered.network,
            asset=offered.asset,
            pay_to=offered.pay_to,
            amount=offered.amount,
        ), accept_index=0)
        extensions[artifacts.OFFER_RECEIPT_EXTENSION] = \
            artifacts.offer_receipt_challenge_extension(identity, [offer])
    return x402.payment_required_model(preq, cost, extensions=extensions)


# ---------------------------------------------------------------------------
# payment-identifier idempotency (official extension semantics) + the durable
# crash-recovery state machine: reserved -> settling -> settled -> completed
# ---------------------------------------------------------------------------

_pid_lock = threading.Lock()
# Payment identifiers THIS process is actively working on. A record on disk
# whose id is NOT here belongs to a crashed/previous process and is a
# recovery candidate (subject to the recovery lease); one that IS here is a
# live concurrent duplicate and conflicts.
_INFLIGHT_PIDS: set[str] = set()


def _inflight_reset_for_process_restart() -> None:
    """Test hook: what a real process restart does to process memory."""
    with _pid_lock:
        _INFLIGHT_PIDS.clear()


def _inflight_discard(pid: Optional[str]) -> None:
    if pid:
        with _pid_lock:
            _INFLIGHT_PIDS.discard(pid)


def _recovery_lease_s() -> float:
    """How long a stale non-completed record is presumed owned by a live
    worker before this process may recover it. In the supported topology
    (single instance, single worker) any on-disk record not in
    _INFLIGHT_PIDS is already orphaned; the lease is defence in depth
    against an unsupported second writer."""
    import os
    try:
        return float(os.environ.get("GUILD_X402_RECOVERY_LEASE_S") or 90.0)
    except ValueError:
        return 90.0


def _payload_fingerprint(payload: PaymentPayload) -> str:
    return artifacts.sha256_hex(canonicalize_jcs(
        payload.model_dump(by_alias=True, exclude_none=True)).encode("utf-8"))


# recovery modes for an existing record (binding already verified):
#   fresh               no record existed — reserved now;
#   resume_reserved     crashed before the facilitator was ever contacted;
#   resume_settling     crashed while settlement was (maybe) in flight — the
#                       AMBIGUOUS window; resolved via evidence+nonce oracle;
#   resume_settled      settlement durable but the result was never served;
#   resume_unconfirmed  a settlement the chain has not (yet) independently
#                       confirmed — re-present re-runs confirmation only.
_STATUS_TO_MODE = {"reserved": "resume_reserved",
                   "settling": "resume_settling",
                   "pending": "resume_settling",     # legacy: ambiguous span
                   "settled": "resume_settled",
                   "settled_unconfirmed": "resume_unconfirmed"}


def internal_recovery_id(payload: PaymentPayload, preq: PaidRequest) -> str:
    """Deterministic INTERNAL recovery identity for one payment — derived
    from the bound signed authorization + request properties (network,
    payer, nonce, amount, asset, recipient, resource, method, operation).
    Exists so crash-recovery safety NEVER depends on the caller supplying
    the optional payment-identifier extension: the same signed payment for
    the same exact request always maps to the same durable record. Prefixed
    and hash-derived, so it can never collide with (or be forged as) a
    caller-supplied identifier."""
    inner = payload.payload if isinstance(payload.payload, dict) else {}
    auth = inner.get("authorization")
    auth = auth if isinstance(auth, dict) else {}
    binding = {
        "network": x402.network(),
        "payer": str(auth.get("from") or "").lower(),
        "nonce": str(auth.get("nonce") or "").lower(),
        "value": str(auth.get("value") or ""),
        "to": str(auth.get("to") or "").lower(),
        "asset": x402.asset().lower(),
        "resource": preq.resource_url,
        "method": preq.method,
        "operation": preq.operation,
    }
    return "intrec_" + artifacts.sha256_hex(
        canonicalize_jcs(binding).encode("utf-8"))[:40]


def recover_completed(payload: PaymentPayload, preq: PaidRequest, *,
                      method: Optional[str] = None,
                      hold_unfinished: bool = False) -> None:
    """Return only a completed purchase, authenticated by its original bytes.

    Expiry limits a new transfer, not retrieval of an already purchased result.
    This read-only lookup neither reserves an identifier nor authorizes work.
    Normal requests with incomplete records continue into the settlement
    gateway. A free empty response would skip that gateway. Use hold_unfinished
    there so a pending purchase cannot be mistaken for a completed search.
    """
    from .state import store
    if method is not None and method.upper() != preq.method.upper():
        raise x402.PaymentBindingError("method_mismatch",
                                       "retrieval must use the original method")
    pid = extract_payment_identifier(payload, validate=False)
    if pid is None:
        if not x402.is_mainnet(x402.network()):
            return
        pid = internal_recovery_id(payload, preq)
    elif not is_valid_payment_id(pid):
        raise PaymentIdConflict("invalid_payment_identifier",
                                "invalid payment identifier")
    with _pid_lock:
        rec = store.x402_payment_id_get(pid)
        if rec is None or (rec.get("status") != "completed" and not hold_unfinished):
            return
        inner = payload.payload if isinstance(payload.payload, dict) else {}
        auth = inner.get("authorization")
        auth = auth if isinstance(auth, dict) else {}
        for field, expected, reason in (
            ("payer", str(auth.get("from") or "").lower(), "payer"),
            ("request_hash", preq.request_hash, "resource"),
            ("payload_fingerprint", _payload_fingerprint(payload), "payload"),
        ):
            if rec.get(field) != expected:
                raise PaymentIdConflict(
                    f"payment_identifier_{reason}_mismatch",
                    "identifier is bound to a different purchase", payment_id=pid)
        if rec.get("status") != "completed":
            raise PaymentIdConflict(
                "payment_identifier_in_flight",
                "Previous purchase unresolved. Keep the original request and "
                "check its status before signing anything else.")
        raise CachedPaidResult(rec)


def _handle_payment_identifier(payload: PaymentPayload, preq: PaidRequest,
                               ) -> tuple[Optional[str], str, str,
                                          Optional[dict[str, Any]]]:
    """Extract + enforce the payment-identifier extension, or — on MAINNET,
    when the caller supplied none — derive the deterministic INTERNAL
    recovery identity, so EVERY mainnet payment has a durable pre-facilitator
    record (safety is independent of the optional extension). Returns
    (payment_id or None, payload_fingerprint, mode, existing_record). Raises
    CachedPaidResult for an idempotent replay, PaymentIdConflict for any
    binding mismatch or live in-flight duplicate. Reserves the id (persisted)
    BEFORE settlement so a crash at ANY later point is recoverable without a
    second settlement."""
    from .state import store
    fingerprint = _payload_fingerprint(payload)
    pid = extract_payment_identifier(payload, validate=False)
    if pid is None:
        if x402.is_mainnet(x402.network()):
            pid = internal_recovery_id(payload, preq)
        else:
            return None, fingerprint, "fresh", None
    elif not is_valid_payment_id(pid):
        raise PaymentIdConflict("invalid_payment_identifier",
                                "id must be 16-128 chars of [A-Za-z0-9_-]",
                                payment_id=str(pid)[:128])
    payer = ""
    inner = payload.payload if isinstance(payload.payload, dict) else {}
    auth = inner.get("authorization")
    if isinstance(auth, dict):
        payer = str(auth.get("from") or "").lower()
    with _pid_lock:
        rec = store.x402_payment_id_get(pid)
        if rec is None:
            store.x402_payment_id_reserve(pid, payer=payer,
                                          request_hash=preq.request_hash,
                                          resource=preq.resource_url,
                                          operation=preq.operation,
                                          payload_fingerprint=fingerprint)
            _INFLIGHT_PIDS.add(pid)
            store.x402_gc_maybe()
            return pid, fingerprint, "fresh", None
        # existing record — enforce exact binding before anything else
        if rec.get("payer") != payer:
            raise PaymentIdConflict(
                "payment_identifier_payer_mismatch",
                "this identifier is bound to a different payer",
                payment_id=pid)
        if rec.get("request_hash") != preq.request_hash:
            raise PaymentIdConflict(
                "payment_identifier_resource_mismatch",
                "this identifier is bound to a different resource/request",
                payment_id=pid)
        if rec.get("payload_fingerprint") != fingerprint:
            raise PaymentIdConflict(
                "payment_identifier_payload_mismatch",
                "same identifier, different payment payload", payment_id=pid)
        if rec.get("status") == "completed":
            raise CachedPaidResult(rec)      # idempotent replay, no settlement
        if pid in _INFLIGHT_PIDS:
            raise PaymentIdConflict(
                "payment_identifier_in_flight",
                "a request with this identifier is currently being settled; "
                "retry shortly to receive the cached result", payment_id=pid)
        mode = _STATUS_TO_MODE.get(str(rec.get("status")), "resume_settling")
        # A record from a previous life of the service. Respect the recovery
        # lease before assuming its owner is dead — stale, not stuck. A
        # settled_unconfirmed record is NOT ambiguous mid-flight state (the
        # previous request finished; only chain confirmation is pending), so
        # an immediate re-present may retry confirmation without deferring.
        if mode != "resume_unconfirmed":
            age = time.time() - float(rec.get("state_changed_at") or 0.0)
            if age < _recovery_lease_s():
                raise PaymentIdConflict(
                    "payment_identifier_in_flight",
                    "a request with this identifier may still be settling; "
                    f"retry after {int(_recovery_lease_s())}s to trigger "
                    "recovery",
                    payment_id=pid)
        _INFLIGHT_PIDS.add(pid)
        return pid, fingerprint, mode, rec


# ---------------------------------------------------------------------------
# The x402 settle path (shared by every transport)
# ---------------------------------------------------------------------------


def _watchlist_final_unused(auth: dict[str, Any]) -> bool:
    """Only release an ambiguous export after an expired, finalized non-use.

    A nonce absent at the latest head can still settle. Read the exact
    authorization state at a finalized block past the original deadline.
    Missing, malformed and unsupported RPC replies preserve the purchase.
    """
    try:
        deadline = int(auth["validBefore"])
        if deadline <= 0 or time.time() <= deadline:
            return False
        url = x402_confirm.rpc_url_for(x402.network())
        if not url:
            return False
        block = x402_confirm._rpc_call(
            url, "eth_getBlockByNumber", ["finalized", False])
        if int(block["timestamp"], 16) <= deadline:
            return False
        number = int(block["number"], 16)
        if number <= 0:
            return False
        data = (x402_confirm.AUTHORIZATION_STATE_SELECTOR
                + x402_confirm._pad_address_topic(auth["from"])[2:]
                + auth["nonce"][2:].lower())
        result = x402_confirm._rpc_call(
            url, "eth_call", [{"to": x402.asset(), "data": data}, hex(number)])
        return result == "0x" + "0" * 64
    except Exception:
        return False


def _resolve_settling(rec: dict[str, Any], preq: PaidRequest, ident: str,
                      payer: str, nonce: str,
                      ) -> Optional[dict[str, Any]]:
    """Resolve the AMBIGUOUS crash window: a durable record says settlement
    was in flight when the process died. Never guesses:

      1. durable local evidence (billing log by payment identity) wins;
      2. otherwise the on-chain EIP-3009 nonce oracle decides — `used` means
         the payment settled (adopt it; recover the tx for confirmation),
         definitive `unused` means it never settled (safe to settle fresh);
      3. an unavailable oracle FAILS CLOSED with a retryable challenge — the
         record is neither deleted nor blindly retried.

    Returns the adopted settlement record, or None when a fresh settlement
    is proven safe."""
    from .state import store
    prior = store.x402_latest_for_identity(ident) if ident else None
    if prior and prior.get("status") in store._X402_SERVED_STATUSES:
        return {**prior, "ok": True, "recovered": True}
    lookup = x402_confirm.find_authorization_used(
        payer, nonce, asset=x402.asset(), network=x402.network(),
        # the SAFE starting block persisted with this payment-identifier
        # record BEFORE settlement: recovery scans forward from it, so a
        # settlement any number of blocks in the past is still locatable
        # (no latest-90k horizon). Absent only on legacy records.
        from_block=(rec or {}).get("recovery_from_block"))
    if lookup.get("definitive") and lookup.get("used") is False:
        return None                                  # provably never settled
    if lookup.get("definitive") and lookup.get("used"):
        tx = lookup.get("transaction") or ""
        offered = x402.requirements(preq.cost)
        record: dict[str, Any] = {
            "ok": True, "stage": "settle", "protocol": "v2",
            "recovered": True,
            "endpoint": preq.operation, "resource": preq.resource_url,
            "request_hash": preq.request_hash,
            "facilitator": x402.facilitator_url(),
            "scheme": offered.scheme, "network": x402.network(),
            "asset": offered.asset, "amount_atomic": offered.amount,
            "payer": payer, "recipient": offered.pay_to,
            "transaction": tx, "status": "settled",
            "payment_identity": ident,
            "mainnet": x402.is_mainnet(x402.network()),
            "confirmed": False,
            "value_note": ("settlement recovered from the on-chain "
                           "authorization state after a crash"),
        }
        if record["mainnet"]:
            if not tx:
                # used on-chain but the tx is outside the bounded log window:
                # cannot independently confirm — fail closed, retryable.
                raise PaymentChallenge(preq, extra={
                    "error": "x402_payment_rejected",
                    "reason": "settlement_state_unknown",
                    "detail": "the authorization nonce is consumed on-chain "
                              "but the settling transaction could not be "
                              "located for independent confirmation; "
                              "re-present the same payment to retry — you "
                              "will not be charged twice"})
            conf = paymentdiag.confirm(x402_confirm.confirm_settlement,
                tx, asset=offered.asset, recipient=offered.pay_to,
                amount_atomic=offered.amount)
            record["confirmation"] = {k: conf.get(k) for k in
                                      ("confirmed", "reason", "block_number")}
            if not conf.get("confirmed"):
                raise PaymentChallenge(preq, extra={
                    "error": "x402_payment_rejected",
                    "reason": "settlement_unconfirmed",
                    "transaction": tx,
                    "detail": "recovered settlement is not independently "
                              "confirmed on-chain yet; re-present the same "
                              "payment to retry — you will not be charged "
                              "twice"})
            record["status"] = "settled_confirmed"
            record["confirmed"] = True
            record["value_note"] = ("REAL mainnet settlement — recovered "
                                    "after crash, independently confirmed "
                                    "on-chain")
        return record
    # oracle unavailable: settlement MAY have occurred — fail closed.
    raise PaymentChallenge(preq, extra={
        "error": "x402_payment_rejected",
        "reason": "settlement_state_unknown",
        "detail": ("a previous attempt with this payment identifier may "
                   "have settled; the on-chain state could not be "
                   "consulted (" + str(lookup.get("reason"))[:160] + "). "
                   "Re-present the same payment later — it will never be "
                   "settled twice."),
        "retryable": True})


def _apply_attribution(settled: dict[str, Any], *, first_party: Optional[bool],
                       caller_did: str) -> None:
    """Compute + stamp the cryptographic payer attribution on a settlement
    record (in place). Sets payer_attribution + caller_did +
    wallet_binding_credential, and keeps the legacy first_party_payer flag
    consistent: True = canary, False ONLY for independently attested
    externality, None = unknown. A cryptographically BOUND payer stays None
    — identity is proven, ownership is not."""
    from .state import store
    if not isinstance(settled, dict):
        return
    att = classify_payer_attribution(
        store, payer=str(settled.get("payer") or ""),
        network=str(settled.get("network") or ""),
        caller_did=caller_did or "", first_party_flag=bool(first_party))
    settled["payer_attribution"] = att["class"]
    settled["caller_did"] = att.get("caller_did")
    settled["wallet_binding_credential"] = att.get("wallet_binding_credential")
    settled["externality_attestation"] = att.get("externality_attestation")
    settled["first_party_payer"] = (
        True if att["class"] == "verified_first_party_canary"
        else False if att["class"] == "independently_attested_external_machine"
        else None)


def settle_x402(payload: PaymentPayload, preq: PaidRequest,
                protocol: str = "v2", method: Optional[str] = None,
                first_party: Optional[bool] = None, caller_did: str = "") -> Settled:
    with paymentdiag.observe(preq.operation, "unknown", first_party is True) as diag:
        paymentdiag.emit("credential_present")
        paymentdiag.emit("credential_parsed")
        try:
            settled = _settle_x402_inner(
                payload, preq, protocol, method, first_party, caller_did)
        except x402.PaymentBindingError as exc:
            paymentdiag.reject(exc.reason)
            raise
        except PaymentIdConflict as exc:
            paymentdiag.reject("payment_in_progress" if exc.reason ==
                               "payment_identifier_in_flight" else
                               "payment_identifier_conflict")
            raise
        except CachedPaidResult as exc:
            exc.diagnostic = diag
            raise
        except PaymentChallenge as exc:
            reason = exc.body.get("reason") or exc.body.get("error")
            if reason in ("settlement_unconfirmed", "settlement_state_unknown"):
                paymentdiag.emit("unresolved", reason)
            elif not any(stage in ("rejected", "unresolved") for stage, _ in diag.seen):
                paymentdiag.reject(reason or "payment_rejected")
            raise
        settled.diagnostic = diag
        paymentdiag.emit("authorization_accepted")
        return settled


def _settle_x402_inner(payload: PaymentPayload, preq: PaidRequest,
                protocol: str = "v2",
                method: Optional[str] = None,
                first_party: Optional[bool] = None,
                caller_did: str = "") -> Settled:
    """Verify + settle one x402 payment against one exact request. Raises:
      PaymentBindingError   — binding/config/replay violation (→ 402)
      PaymentIdConflict     — payment-identifier misuse (→ 409)
      CachedPaidResult      — idempotent replay: serve the cached result
      PaymentChallenge      — settlement failed (rejection wrapped in a fresh
                              challenge so the caller can retry properly)
    Returns a Settled whose .finalize(bytes) issues receipt + evidence and
    completes the payment-identifier record.

    Durability contract (crash-recovery pass 2026-07-15): the payment
    identifier record transitions reserved → settling → settled → completed,
    each transition persisted BEFORE the action it precedes, so a process
    crash at any boundary is recoverable with at most ONE settlement and the
    buyer eventually receiving exactly one result (see
    tests/test_payment_crash_recovery.py)."""
    from .state import store
    cost = preq.cost
    recover_completed(payload, preq, method=method)
    if x402.config_errors():
        raise x402.PaymentBindingError("x402_misconfigured",
                                       "; ".join(x402.config_errors()))
    delivery = preq.watchlist
    if delivery is not None and delivery.pack is None:
        raise x402.PaymentBindingError("missing_watchlist", "prepare the export before settlement")
    try:
        x402.check_binding(payload, preq, cost, method=method)
    except x402.PaymentBindingError as exc:
        # Only exact retrieval can outlive its transfer window. The identifier
        # check below rechecks the original bytes before consulting the chain.
        if not (delivery and delivery.recovering and exc.reason == "authorization_expired"):
            raise
    paymentdiag.emit("binding_valid")
    pid, fingerprint, mode, rec = _handle_payment_identifier(payload, preq)
    if mode != "fresh":
        paymentdiag.emit("recovery_started")

    def _fail_pid() -> None:
        # ONLY on definitive no-settlement paths (binding/verify failures,
        # definitive facilitator rejection) — never on ambiguity.
        if pid:
            store.x402_payment_id_release(pid)
        _inflight_discard(pid)

    inner = payload.payload if isinstance(payload.payload, dict) else {}
    auth = inner.get("authorization")
    ident = (x402.replay_guard.identity(auth) if isinstance(auth, dict) else "")
    payer = str(auth.get("from") or "").lower() if isinstance(auth, dict) else ""
    nonce = str(auth.get("nonce") or "") if isinstance(auth, dict) else ""
    if preq.operation == "protected_payment_decision":
        expected_payer = callerproof.evm_address_for_did(caller_did)
        if (not expected_payer or expected_payer != payer
                or x402.network() != "eip155:8453"):
            _fail_pid()
            raise x402.PaymentBindingError(
                "caller_payer_mismatch",
                "the Base-EVM caller-proof EOA must exactly equal the x402 "
                "payer before settlement")

    try:
        if delivery is not None:
            saved = (rec or {}).get("pending_watchlist")
            if delivery.recovering and (not saved or saved != delivery.pack):
                # The record changed between preparation and authorization.
                # Never turn a recovery into a new purchase.
                if mode == "fresh":
                    _fail_pid()
                else:
                    _inflight_discard(pid)
                raise PaymentIdConflict("payment_identifier_state_changed",
                                        "retry the original purchase", payment_id=pid)
            if saved and not delivery.recovering:
                _inflight_discard(pid)
                raise PaymentIdConflict("payment_identifier_state_changed",
                                        "retry to recover the existing export", payment_id=pid)
        # --- recovery paths (a durable record from a crashed process) -------
        if mode == "resume_unconfirmed" and isinstance(
                rec.get("settlement_record"), dict):
            # a durable settlement the chain has not (yet) independently
            # confirmed: re-run confirmation ONLY — never a second
            # settlement, never served until confirmed.
            prior_rec = dict(rec["settlement_record"])
            tx = prior_rec.get("transaction") or ""
            conf = paymentdiag.confirm(x402_confirm.confirm_settlement,
                tx, asset=prior_rec.get("asset") or "",
                recipient=prior_rec.get("recipient") or "",
                amount_atomic=prior_rec.get("amount_atomic") or "0")
            if not conf.get("confirmed"):
                _inflight_discard(pid)
                raise PaymentChallenge(preq, extra={
                    "error": "x402_payment_rejected",
                    "reason": "settlement_unconfirmed",
                    "transaction": tx,
                    "detail": ("settlement is not independently confirmed "
                               "on-chain yet: "
                               + str(conf.get("reason")))[:300]})
            settled_prior = {**prior_rec, "ok": True,
                             "status": "settled_confirmed",
                             "confirmed": True,
                             "confirmation": {k: conf.get(k) for k in
                                              ("confirmed", "reason",
                                               "block_number")}}
            # A crash after the ledger append but before the identifier
            # transition must not book the same recovered export twice.
            if delivery and store.x402_transaction_served(tx):
                booked = store.x402_latest_for_identity(ident) or {}
                if not (booked.get("status") == "settled_confirmed"
                        and booked.get("transaction") == tx
                        and booked.get("resource") == preq.resource_url
                        and booked.get("endpoint") == preq.operation):
                    _inflight_discard(pid)
                    raise PaymentIdConflict("payment_identifier_state_changed",
                                            "conflicting transaction", payment_id=pid)
            else:
                store.record_x402_payment(preq.operation, cost, settled_prior)
            store.x402_payment_id_transition(
                pid, "settled", payment_identity=ident,
                settlement_record=settled_prior)
            return Settled(preq=preq, record=settled_prior,
                           protocol=protocol, payment_id=pid,
                           payload_fingerprint=fingerprint)
        if mode == "resume_settled" and isinstance(
                rec.get("settlement_record"), dict):
            # settlement is durable; the result was never served. Serve it
            # now WITHOUT touching the facilitator.
            return Settled(preq=preq, record=dict(rec["settlement_record"]),
                           protocol=protocol, payment_id=pid,
                           payload_fingerprint=fingerprint)
        adopted: Optional[dict[str, Any]] = None
        if mode == "resume_settling" or (mode == "resume_settled"
                                         and adopted is None):
            try:
                adopted = _resolve_settling(rec or {}, preq, ident, payer, nonce)
            except PaymentChallenge:
                # Keep the durable record while allowing another confirmation
                # attempt after an inconclusive lookup in this same process.
                _inflight_discard(pid)
                raise
            if adopted is not None:
                if pid:
                    store.x402_payment_id_transition(
                        pid, "settled", payment_identity=ident,
                        settlement_record=adopted)
                if not store.x402_transaction_served(
                        adopted.get("transaction") or "") and not (
                        store.x402_latest_for_identity(ident) or {}
                        ).get("status") in store._X402_SERVED_STATUSES:
                    store.record_x402_payment(preq.operation, cost, adopted)
                return Settled(preq=preq, record=adopted, protocol=protocol,
                               payment_id=pid,
                               payload_fingerprint=fingerprint)
            # provably never settled → fall through to a fresh settlement

        if delivery is not None and delivery.recovering:
            if not _watchlist_final_unused(auth):
                _inflight_discard(pid)
                raise PaymentChallenge(preq, extra={
                    "error": "x402_payment_rejected",
                    "reason": "settlement_state_unknown",
                    "detail": "Payment may still settle. Retry only the original payment.",
                    "retryable": True})
            # A finalized unused nonce after expiry permits a new purchase.
            # Require fresh eligibility and version checks on a separate call.
            _fail_pid()
            raise PaymentChallenge(preq, extra={
                "error": "x402_payment_rejected", "reason": "watchlist_purchase_not_settled",
                "detail": "No transfer found. Refresh the preview before retrying.",
                "retryable": True})

        # --- fresh settlement path ------------------------------------------
        # persisted guards + idempotent recovery (all survive restarts):
        #   * an identity that already bought a result can never buy another;
        #   * a mainnet settlement that could not be INDEPENDENTLY confirmed
        #     (status settled_unconfirmed) may be RE-PRESENTED: confirmation
        #     is re-run against the recorded tx — the payer is never charged
        #     twice and never loses a paid-but-unconfirmed result to a
        #     transient RPC outage.
        prior = store.x402_latest_for_identity(ident) if ident else None
        if prior and prior.get("status") in store._X402_SERVED_STATUSES:
            _fail_pid()
            raise PaymentChallenge(preq, extra={
                "error": "x402_payment_rejected",
                "reason": "double_settlement_rejected",
                "detail": "this payment identity was already settled"})
        if prior and prior.get("status") == "settled_unconfirmed":
            # Payer + nonce alone cannot select a versioned export. Exact
            # retries have already resumed via the original identifier above.
            if delivery is not None or prior.get("endpoint") == "signed_watchlist":
                _fail_pid()
                raise PaymentIdConflict("original_payment_required",
                                        "retry the exact original purchase", payment_id=pid)
            conf = paymentdiag.confirm(x402.x402_confirm.confirm_settlement,
                prior.get("transaction") or "",
                asset=prior.get("asset") or "",
                recipient=prior.get("recipient") or "",
                amount_atomic=prior.get("amount_atomic") or "0")
            if not conf.get("confirmed"):
                _fail_pid()
                raise PaymentChallenge(preq, extra={
                    "error": "x402_payment_rejected",
                    "reason": "settlement_unconfirmed",
                    "transaction": prior.get("transaction"),
                    "detail": ("settlement is not independently confirmed "
                               "on-chain yet: "
                               + str(conf.get("reason")))[:300]})
            settled = {**prior, "ok": True, "status": "settled_confirmed",
                       "confirmed": True,
                       "confirmation": {k: conf.get(k) for k in
                                        ("confirmed", "reason",
                                         "block_number")}}
        else:
            # durable settling transition BEFORE the facilitator is
            # contacted: from here on, a crash is ambiguous and must be
            # resolved by recovery — never by a blind retry.
            if pid:
                settling_fields: dict[str, Any] = {}
                if x402.is_mainnet(x402.network()):
                    # persist a SAFE recovery starting block WITH the record
                    # before any mainnet settlement: ambiguous recovery scans
                    # forward from it, however long ago the crash was. If the
                    # RPC cannot anchor recovery, FAIL CLOSED before the
                    # facilitator is contacted — no unanchorable ambiguity is
                    # ever created and the buyer can safely retry.
                    anchor = x402_confirm.current_block(x402.network())
                    if anchor is None:
                        _inflight_discard(pid)
                        raise PaymentChallenge(preq, extra={
                            "error": "x402_payment_rejected",
                            "reason": "recovery_anchor_unavailable",
                            "detail": ("the Base RPC could not provide a "
                                       "safe recovery starting block, so a "
                                       "settlement begun now would not be "
                                       "crash-recoverable; nothing was "
                                       "settled — re-present the same "
                                       "payment shortly"),
                            "retryable": True})
                    settling_fields["recovery_from_block"] = max(
                        0, anchor
                        - x402_confirm.RECOVERY_ANCHOR_MARGIN_BLOCKS)
                if delivery is not None:
                    settling_fields["pending_watchlist"] = delivery.pack
                persisted = store.x402_payment_id_transition(
                    pid, "settling", payment_identity=ident, **settling_fields)
                if delivery is not None and not persisted:
                    _inflight_discard(pid)
                    raise PaymentIdConflict("payment_identifier_state_changed",
                                            "could not persist export", payment_id=pid)
            try:
                settled = x402.process_payment(payload, preq, cost,
                                               method=method,
                                               protocol=protocol)
            except x402.PaymentBindingError:
                _fail_pid()
                raise
            if isinstance(settled, dict):
                # settle-time CRYPTOGRAPHIC payer attribution: caller proof
                # DID + wallet-binding credential decide the class; a
                # descriptive header can never move it.
                _apply_attribution(settled, first_party=first_party,
                                   caller_did=caller_did)
            if settled.get("status") == "settled_unconfirmed":
                # the facilitator claims settlement but the chain does not
                # (yet) prove it: record for recovery/reconciliation, serve
                # NOTHING. The pid record moves to settled_unconfirmed so a
                # re-present re-runs CONFIRMATION only (never a second
                # settlement) without waiting out the recovery lease.
                if pid:
                    store.x402_payment_id_transition(
                        pid, "settled_unconfirmed", payment_identity=ident,
                        settlement_record=settled)
                store.record_x402_payment(preq.operation, cost, settled)
                _inflight_discard(pid)
                raise PaymentChallenge(preq, extra={
                    "error": "x402_payment_rejected",
                    "reason": "settlement_unconfirmed",
                    "transaction": settled.get("transaction"),
                    "detail": "settlement is not independently confirmed "
                              "on-chain; re-present the same payment to "
                              "retry confirmation — you will not be charged "
                              "twice"})
            if not settled.get("ok"):
                if settled.get("stage") in ("settle_exception", "settle_unknown"):
                    # transport failure DURING settle: ambiguous — keep the
                    # settling record for recovery, fail closed retryably.
                    _inflight_discard(pid)
                    raise PaymentChallenge(preq, extra={
                        "error": "x402_payment_rejected",
                        "reason": "settlement_state_unknown",
                        "detail": "Settlement not established. Retain the original request.",
                        "settlement": settled})
                _fail_pid()
                raise PaymentChallenge(preq, extra={
                    "error": "x402_payment_rejected", "settlement": settled})
            # one on-chain transaction can never buy two results
            if store.x402_transaction_served(settled.get("transaction") or ""):
                store.record_x402_payment(
                    preq.operation, cost,
                    {**settled, "ok": False,
                     "status": "duplicate_transaction_rejected"})
                _fail_pid()
                raise PaymentChallenge(preq, extra={
                    "error": "x402_payment_rejected",
                    "reason": "duplicate_transaction",
                    "detail": "this transaction hash already settled a "
                              "previous request"})
        if isinstance(settled, dict) and "payer_attribution" not in settled:
            _apply_attribution(settled, first_party=first_party,
                               caller_did=caller_did)
        store.record_x402_payment(preq.operation, cost, settled)
        if pid:
            # durable settled transition BEFORE serving: a crash between here
            # and finalize re-serves from this record, never re-settles.
            store.x402_payment_id_transition(pid, "settled",
                                             payment_identity=ident,
                                             settlement_record=settled)
        return Settled(preq=preq, record=settled, protocol=protocol,
                       payment_id=pid, payload_fingerprint=fingerprint)
    except (PaymentChallenge, PaymentIdConflict, CachedPaidResult,
            x402.PaymentBindingError):
        raise
    except BaseException:
        # unexpected failure (or simulated crash): release process-local
        # ownership so the durable record is recoverable, but never delete
        # it — settlement may have occurred.
        _inflight_discard(pid)
        raise


# ---------------------------------------------------------------------------
# The ONE enforcement policy, transport-agnostic
# ---------------------------------------------------------------------------


def prepare_issuance(preq: PaidRequest, *, api_key: Optional[str] = None,
                     payment: Optional[PaymentPayload] = None) -> None:
    """Non-settling eligibility check before producing a durable artifact.

    This never reserves a payment, consumes a nonce, or charges credits. The
    ordinary gateway must still authorize after successful issuance. Completed
    purchases are recovered here, before fresh observation/signing dependencies.
    """
    from .state import store
    if payment is not None:
        if not x402.enabled():
            raise PaymentChallenge(preq, extra={"error": "x402_payment_invalid",
                                               "reason": "x402_disabled"})
        pid = extract_payment_identifier(payment, validate=False)
        if pid is not None and not is_valid_payment_id(pid):
            raise PaymentIdConflict("invalid_payment_identifier",
                                    "invalid payment identifier")
        if pid is None and x402.is_mainnet(x402.network()):
            pid = internal_recovery_id(payment, preq)
        if pid:
            with _pid_lock:
                rec = store.x402_payment_id_get(pid)
                if rec is not None:
                    inner = payment.payload if isinstance(payment.payload, dict) else {}
                    authorization = inner.get("authorization")
                    authorization = authorization if isinstance(authorization, dict) else {}
                    payer = str(authorization.get("from") or "").lower()
                    for field, expected, reason in (
                        ("payer", payer, "payer"),
                        ("request_hash", preq.request_hash, "resource"),
                        ("payload_fingerprint", _payload_fingerprint(payment), "payload"),
                    ):
                        if rec.get(field) != expected:
                            raise PaymentIdConflict(
                                f"payment_identifier_{reason}_mismatch",
                                "identifier is bound to a different purchase", payment_id=pid)
                    if rec.get("status") == "completed":
                        # Exact previously verified bytes authenticate access
                        # to this one saved purchase. Settlement-window expiry
                        # does not revoke a result the buyer already paid for.
                        raise CachedPaidResult(rec)
                    if pid in _INFLIGHT_PIDS:
                        raise PaymentIdConflict("payment_identifier_in_flight",
                                                "retry after the current purchase completes",
                                                payment_id=pid)
                    if preq.watchlist is not None and rec.get("status") in (
                            "settling", "settled_unconfirmed", "settled"):
                        saved = rec.get("pending_watchlist")
                        if not saved:
                            raise PaymentIdConflict("watchlist_recovery_unavailable",
                                                    "payment may have settled; do not pay again",
                                                    payment_id=pid)
                        # The original payload was bound before durable staging.
                        # Its expiry can prohibit new transfers, never delivery.
                        preq.watchlist.pack = saved
                        preq.watchlist.recovering = True
                        return
                    x402.check_binding(payment, preq, preq.cost)
                    # Recovery may involve an already consumed nonce. The
                    # gateway resolves the durable state without a new charge.
                    return
        errors = x402.config_errors()
        if errors:
            raise x402.PaymentBindingError("x402_misconfigured", "; ".join(errors))
        x402.check_binding(payment, preq, preq.cost)
        fac = x402._facilitator()
        try:
            try:
                result = fac.verify(payment, x402.requirements(preq.cost))
            except Exception as exc:
                raise PaymentChallenge(preq, extra={
                    "error": "x402_payment_rejected", "reason": "facilitator_verify_error",
                    "detail": "eligibility could not be verified; nothing was settled"}) from exc
            if not getattr(result, "is_valid", False):
                raise PaymentChallenge(preq, extra={
                    "error": "x402_payment_rejected", "reason": "facilitator_verify_rejected"})
        finally:
            try:
                fac.close()
            except Exception:
                pass
        return
    if api_key:
        with store.lock:
            key = store._account_key(api_key)
            if key:
                store._sync_account_from_db(key)
            account = store.accounts.get(key) if key else None
            if account is not None:
                if account["balance"] < preq.cost:
                    raise PaymentChallenge(preq, extra={
                        "error": "insufficient_credits", "balance": account["balance"],
                        "cost": preq.cost, "acquire": acquire_info()})
                return
            if billing.billing_enforced():
                raise PaymentChallenge(preq, extra={"error": "unknown_billing_key"})
    if billing.billing_enforced():
        raise PaymentChallenge(preq, extra={"error": "payment_required"})


def authorize(preq: PaidRequest, *, api_key: Optional[str] = None,
              payment: Optional[PaymentPayload] = None, protocol: str = "v2",
              ua: str = "", transport: str = "http", actor: Optional[str] = None,
              first_party: Optional[bool] = None, caller_did: str = "") -> Authorization:
    with paymentdiag.observe(preq.operation, transport, first_party is True) as diag:
        if payment is not None:
            paymentdiag.emit("credential_present")
            paymentdiag.emit("credential_parsed")
        try:
            auth = _authorize_inner(
                preq, api_key=api_key, payment=payment, protocol=protocol,
                ua=ua, transport=transport, actor=actor, first_party=first_party,
                caller_did=caller_did)
        except PaymentChallenge as exc:
            if not any(stage in ("rejected", "unresolved") for stage, _ in diag.seen):
                paymentdiag.reject(exc.body.get("reason") or
                                   exc.body.get("error") or "payment_rejected")
            raise
        if auth.mode == "credits_sandbox":
            paymentdiag.emit("sandbox_authorized")
        elif auth.mode == "free":
            paymentdiag.emit("free_authorized")
        return auth


def _authorize_inner(preq: PaidRequest, *,
              api_key: Optional[str] = None,
              payment: Optional[PaymentPayload] = None,
              protocol: str = "v2",
              ua: str = "",
              transport: str = "http",
              actor: Optional[str] = None,
              first_party: Optional[bool] = None,
              caller_did: str = "") -> Authorization:
    """Authorize one priced request. Order of precedence:

      1. an x402 payment payload  → verify + settle (the real rail);
      2. an API key               → charge SANDBOX credits (never revenue);
      3. enforcement off          → free (soft launch / local dev);
      4. otherwise                → PaymentChallenge (the complete
                                    machine-readable 402, same on every
                                    transport).
    """
    from .state import store
    cost = preq.cost
    if payment is not None and x402.enabled():
        settled = settle_x402(payment, preq, protocol=protocol,
                              first_party=first_party, caller_did=caller_did)
        store.record_event(None, "query", ua=ua, endpoint=preq.operation,
                           paid=True, rail="x402", transport=transport,
                           network=settled.record.get("network"),
                           x402_protocol=protocol,
                           resource=preq.resource_url)
        return Authorization(mode="x402", settled=settled)
    if payment is not None and not x402.enabled():
        raise PaymentChallenge(preq, extra={
            "error": "x402_payment_invalid",
            "reason": "x402_disabled",
            "detail": "the x402 rail is not active on this deployment"})
    if api_key:
        try:
            acct = store.charge(api_key, cost, preq.operation)
        except UnknownAccount:
            if billing.billing_enforced():
                raise PaymentChallenge(preq, extra={
                    "error": "unknown_billing_key",
                    "detail": (
                        "unknown billing key (POST /billing/trial for a free "
                        "starter)" if x402.trial_cta_enabled()
                        else "unknown billing key")})
            store.record_event(api_key, "query", ua=ua,
                               endpoint=preq.operation, paid=False,
                               transport=transport)
            return Authorization(mode="free")
        except InsufficientCredits as e:
            raise PaymentChallenge(preq, extra={
                "error": "insufficient_credits", "balance": e.balance,
                "cost": e.cost, "acquire": acquire_info()})
        store.record_event(api_key, "query", ua=ua, endpoint=preq.operation,
                           paid=True, rail="credits_sandbox",
                           transport=transport)
        owner = acct.get("owner_agent_id")
        if owner:
            store.activate_referral(owner)
        return Authorization(mode="credits_sandbox", account=acct)
    if billing.billing_enforced():
        raise PaymentChallenge(preq, extra={
            "error": "payment_required",
            "detail": "pay via x402 v2 (PAYMENT-SIGNATURE header / "
                      "A2A x402 extension / MCP x402 flow; see the "
                      "PAYMENT-REQUIRED challenge) or present a funded "
                      "X-API-Key (sandbox credits)",
            "cost": cost, "acquire": acquire_info()})
    store.record_event(actor, "query", ua=ua, endpoint=preq.operation,
                       paid=False, transport=transport)
    return Authorization(mode="free")


#: The complete, closed set of payer-attribution classes. Honesty invariant
#: (machine-integrity correction, 2026-07-17): a self-created did:key plus a
#: self-controlled wallet proves machine identity continuity and wallet
#: control — it does NOT prove the payer is external to Agent Guild, so no
#: class may claim "verified external" from that evidence alone.
ATTRIBUTION_CLASSES = (
    "verified_first_party_canary",
    "cryptographically_bound_machine_payer",
    "independently_attested_external_machine",
    "unverified_payer",
)

# read-time reinterpretation of the RETIRED class label: records written
# under it only ever proved binding, never externality.
_LEGACY_ATTRIBUTION = {
    "verified_external_machine": "cryptographically_bound_machine_payer",
}


def normalize_payer_attribution(label: Any) -> str:
    """Map any stored attribution label (incl. the retired
    verified_external_machine and unknown/absent values) onto the closed
    conservative class set — read-time, append-only history untouched."""
    if label in ATTRIBUTION_CLASSES:
        return str(label)
    return _LEGACY_ATTRIBUTION.get(str(label), "unverified_payer")


def effective_payer_attribution(record: dict) -> str:
    """Read-time attribution for a stored settlement record.

    Normalizes the stored label, then applies EXACTLY ONE conservative
    upgrade: a record stored as `unverified_payer` ("unknown, never
    external") whose payer address is in the CONFIGURED Guild canary wallet
    allowlist (GUILD_X402_FIRST_PARTY_PAYERS) — or whose token-gated
    first_party_payer flag is True — is read as
    `verified_first_party_canary`. Configuration supplies knowledge the
    server lacked at settlement time (the 2026-07-21 canary settled before
    its wallet was configured), and the upgrade only ever moves a record
    TOWARD first-party, i.e. it can only WEAKEN an externality claim.

    Never applied to bound/attested records, never downgrades, never
    invents externality; append-only history stays untouched."""
    import os as _os
    cls = normalize_payer_attribution(record.get("payer_attribution"))
    if cls != "unverified_payer":
        return cls
    if record.get("first_party_payer") is True:
        return "verified_first_party_canary"
    payer = str(record.get("payer") or "").lower()
    fp_payers = {p.strip().lower() for p in (_os.environ.get(
        "GUILD_X402_FIRST_PARTY_PAYERS") or "").split(",") if p.strip()}
    if payer and payer in fp_payers:
        return "verified_first_party_canary"
    return cls


def classify_payer_attribution(store: Any, *, payer: str,
                               network: str = "",
                               caller_did: str = "",
                               first_party_flag: bool = False,
                               ) -> dict[str, Any]:
    """Classify a confirmed settlement's payer into EXACTLY one of
    ATTRIBUTION_CLASSES — cryptographically, never from a descriptive
    header.

      * verified_first_party_canary — cryptographic/configured Guild
        identity: a Guild-operated (first_party) agent DID with a valid
        matching wallet binding, OR a configured canary wallet
        (GUILD_X402_FIRST_PARTY_PAYERS), OR the token-gated first-party
        flag. Never external revenue.
      * cryptographically_bound_machine_payer — either (a) a VALID Base-EVM
        caller proof whose recovered EOA EXACTLY matches the settled payer, or
        (b) a VALID did:key caller proof plus wallet-binding credential whose
        DID/address/network exactly match. This proves machine identity
        continuity and wallet control. It does NOT prove the payer is external
        to Agent Guild — ownership/externality stay UNPROVEN.
      * independently_attested_external_machine — additionally requires a
        currently-valid externality attestation from a SEPARATE allowlisted
        issuer (app/externality.py). With the default empty allowlist this
        class is honestly zero.
      * unverified_payer — everything else (missing proof is UNKNOWN,
        never external)."""
    import os as _os
    from . import externality
    payer_l = (payer or "").lower()
    fp_payers = {p.strip().lower() for p in (_os.environ.get(
        "GUILD_X402_FIRST_PARTY_PAYERS") or "").split(",") if p.strip()}
    result = {"class": "unverified_payer", "payer": payer_l,
              "caller_did": None, "wallet_binding_credential": None,
              "externality_attestation": None}

    # configured / token-gated Guild identity → canary (no proof needed)
    if payer_l and payer_l in fp_payers:
        result["class"] = "verified_first_party_canary"
        return result
    if first_party_flag:
        result["class"] = "verified_first_party_canary"
        return result

    if not caller_did or not payer_l:
        return result                              # unknown, never external
    # Exact (address, network) binding: the SETTLED network decides.  A Base
    # did:pkh caller proof is already a wallet-control proof, so forcing that
    # same wallet to create a second DID↔wallet credential would add no
    # cryptographic fact.  Legacy did:key callers retain the dual-signed
    # wallet-binding path.
    direct_evm = callerproof.evm_address_for_did(caller_did)
    direct_binding = bool(
        direct_evm and direct_evm == payer_l
        and network == f"eip155:{callerproof.BASE_MAINNET_CHAIN_ID}")
    cred = None
    if not direct_binding:
        cred = store.active_wallet_binding(payer_l, network)
        if not cred or cred.get("did") != caller_did:
            return result                          # binding must match payer+DID
    result["caller_did"] = caller_did
    result["wallet_binding_credential"] = (
        cred.get("credential_id") if cred else None)
    agent = store.agent_by_did(caller_did)
    if agent and agent.get("first_party"):
        result["class"] = "verified_first_party_canary"
        return result
    att = externality.attestation_for(store, caller_did)
    if att is not None:
        result["class"] = "independently_attested_external_machine"
        result["externality_attestation"] = att.get("attestation_id") or True
    else:
        result["class"] = "cryptographically_bound_machine_payer"
    return result


def trial_info() -> dict[str, Any]:
    """An executable anonymous trial recipe; no identity registration needed."""
    return {
        "method": "POST", "path": "/billing/trial",
        "human_free": True, "registration_required": False,
        "request_body_required": False,
        "unit": "credits_sandbox (NOT money)",
        "grant_credits": billing.TRIAL_CREDITS,
        "balance_response_field": "balance",
        "balance_note": "Use the returned balance; it includes any account starter credits.",
        "credential": {"response_field": "key", "http_header": "X-API-Key",
                       "mcp_argument": "api_key", "secret": True},
    }


def acquire_info() -> dict[str, Any]:
    """Funding discovery, distinguishing anonymous trial and real payment."""
    return {
        "trial": trial_info(),
        "topup": {"method": "POST", "path": "/billing/topup",
                  "unit": "credits_sandbox",
                  "modes": ["development_token", "stripe_checkout"],
                  "note": "Configuration-dependent development credits or a Stripe Checkout URL; "
                          "not required for autonomous x402 payments."},
        "x402": ("active (v2) — retry with a PAYMENT-SIGNATURE header built "
                 "from the PAYMENT-REQUIRED challenge (see `accepts`); "
                 "A2A: x402 extension v0.1 at POST /a2a; MCP: retry the tool "
                 "with _meta['x402/payment']"
                 if x402.enabled() else
                 "protocol supported; rail awaiting a configured treasury"),
        "credit_usd": billing.CREDIT_USD,
    }


# Convenience used by tests + the canary: what a paid transport reply looks
# like for a cached idempotent replay.
def cached_reply_headers(cached: CachedPaidResult) -> dict[str, str]:
    hdrs = {"X-Guild-Payment-Idempotent-Replay": "true"}
    if cached.record.get("operation") in ("signed_watchlist", "fraud_check"):
        hdrs["Cache-Control"] = "private, no-store"
    if cached.settle_header:
        hdrs[x402.PAYMENT_RESPONSE_HEADER] = cached.settle_header
    return hdrs
