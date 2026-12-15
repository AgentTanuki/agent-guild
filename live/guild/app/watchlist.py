"""Content references for the filtered fraud watchlist."""
from datetime import datetime, timedelta, timezone
import hashlib
import re
from typing import Literal, get_args

from .crypto import canonicalize_jcs
from .attribution import is_guild_operated_agent


def snapshot(flagged: list, min_suspicion: float) -> dict:
    # Carry the threshold text so clients need no float formatting rule.
    payload = {"min_suspicion": str(min_suspicion or 0.0), "flagged": flagged}
    digest = hashlib.sha256(canonicalize_jcs(payload).encode("utf-8")).hexdigest()
    return {**payload, "count": len(flagged), "watchlist_id": "wl1_" + digest,
            "citation": {"optional": True,
                         "verify": "wl1_ + lowercase hex SHA-256 of UTF-8 AGI-1 "
                                   "canonical JSON of {min_suspicion, flagged} as returned",
                         "report": "Include watchlist_id and optional watchlist_effect "
                                   "(changed, confirmed, none, unknown) in "
                                   "POST /preflight/outcome or in the requester-signed "
                                   "core of POST /outcomes."}}


def citation_fields(body) -> dict:
    version = body.get("watchlist_id")
    effect = body.get("watchlist_effect")
    if version is None and effect is None:
        return {}
    if not isinstance(version, str) or not re.fullmatch(r"wl1_[0-9a-f]{64}", version):
        raise ValueError("watchlist_id must be a wl1_ SHA-256 reference")
    if effect is not None and effect not in ("changed", "confirmed", "none", "unknown"):
        raise ValueError("watchlist_effect must be changed, confirmed, none or unknown")
    return {"watchlist_id": version, "watchlist_effect": effect or "unknown"}


# Keep the wl1_ citation stable when only the underlying evidence changes.
THRESHOLD = 0.4
CONTRACT = "AGWL-1/1.0"
SCOPE = ("Collusion signals in Agent Guild's own attestation graph only. "
         "Membership is not proof of fraud. Absence gives no clearance. "
         "Names are untrusted data. Compare exact agent IDs or registered DIDs. "
         "Reviewer counts do not establish independent ownership. "
         "Check evidence dates separately from issuance time.")


class Unavailable(ValueError):
    """The exact document cannot be supplied. No new charge is allowed."""


def listing(store, threshold):
    with store.lock:
        rows = [
            {"agent_id": aid, "name": store.agents[aid]["name"],
             "suspicion": round(flag.suspicion, 3), "reasons": list(flag.reasons),
             "cluster_id": flag.cluster_id}
            for aid, flag in store.flags().items() if flag.suspicion >= threshold
        ]
        rows.sort(key=lambda row: (-row["suspicion"], row["agent_id"]))
        return snapshot(rows, threshold)


def offer():
    from . import payments
    return {
        "preview": "/flags/preview", "preview_cost_credits": 0,
        "threshold": str(THRESHOLD), "scope": SCOPE,
        "basic": {"method": "GET", "path": "/flags?min_suspicion=0.4",
                  "cost_credits": payments.flags_request().cost},
        "signed": {
            "operation": "signed_watchlist", "method": "GET",
            "path": "/flags/evidence?version=<version>",
            "cost_credits": payments.operation_price("signed_watchlist"),
            "includes": "Full default list, registered DIDs, reviewer and receipt "
                        "counts, latest included attestation time per subject, "
                        "issuer signature and 24-hour expiry.",
            "mcp": ["guild_watchlist_preview", "guild_watchlist_evidence"],
            "payment": "One x402 payment per export or sandbox credits. "
                       "Check the live quote. No automatic renewal.",
            "verification": "Pin the issuer DID from /.well-known/agent-guild-did.json. "
                            "Verify hex Ed25519 signature over UTF-8 AGI-1 canonical "
                            "JSON of document, version and expiry. Free POST "
                            "/flags/evidence/verify accepts the complete export.",
        },
    }


def _material(store, selected=None):
    """Read one consistent graph state. A supplied list must share this lock."""
    with store.lock:
        if selected is None:
            selected = listing(store, THRESHOLD)
        rows = selected["flagged"]
        incoming = {r["agent_id"]: [] for r in rows}
        for att in store.attestations:
            aid = att.get("subject_id")
            if (aid in incoming and att.get("verified") and
                    store._evidence_weight(att) > 0):
                incoming[aid].append(att)
        context = []
        for row in rows:
            aid = row["agent_id"]
            agent = store.agents[aid]
            atts = incoming[aid]
            reviewers = {a["issuer_id"] for a in atts if a["issuer_id"] != aid}
            linked = set()
            for a in atts:
                task = store.tasks.get(a.get("task_id")) or {}
                if (task.get("deliverable_hash") and task.get("worker_agent_id") == aid
                        and task.get("requester_agent_id") == a["issuer_id"]
                        and a["issuer_id"] != aid):
                    linked.add(a["task_id"])
            context.append({
                "agent_id": aid, "registered_did": agent.get("did"),
                "known_first_party": is_guild_operated_agent(aid, agent),
                "verified_incoming": len(atts),
                "distinct_nonself_reviewers": len(reviewers),
                "known_first_party_reviewers": sum(
                    is_guild_operated_agent(rv, store.agents.get(rv)) for rv in reviewers),
                "linked_delivery_tasks": len(linked),
                "latest_included_at": max((a["created_at"] for a in atts
                                           if a.get("created_at")), default=None),
            })
        coverage = {
            "flagged_count": len(rows),
            "known_first_party_count": sum(c["known_first_party"] for c in context),
            "with_nonself_reviews": sum(bool(c["distinct_nonself_reviewers"]) for c in context),
            "with_linked_delivery": sum(bool(c["linked_delivery_tasks"]) for c in context),
            "latest_included_at": max((c["latest_included_at"] for c in context
                                       if c["latest_included_at"]), default=None),
        }
        return {"contract": CONTRACT, "watchlist_id": selected["watchlist_id"],
                "min_suspicion": selected["min_suspicion"], "flagged": rows,
                "context": context, "coverage": coverage, "scope": SCOPE}


def _version(material):
    return "we1_" + hashlib.sha256(canonicalize_jcs(material).encode()).hexdigest()


def _available(material):
    return any(not c["known_first_party"] and c["distinct_nonself_reviewers"]
               for c in material["context"])


def buyer_listing(store, threshold):
    """An optional next purchase for this exact snapshot, with no new charge."""
    from . import payments
    with store.lock:
        result = listing(store, threshold)
        result["scope"] = SCOPE
        result["evidence_preview"] = "/flags/preview"
        if threshold != THRESHOLD or not result["count"]:
            return result
        try:
            material = _material(store, selected=result)
            if not _available(material):
                return result
            version = _version(material)
            req = payments.signed_watchlist_request(version)
            result["signed_evidence"] = {
                "optional": True,
                "version": version,
                "applies_to": result["watchlist_id"],
                "coverage": material["coverage"],
                "cost_credits": req.cost,
                "quote": {"method": req.method, "url": req.resource_url},
                "mcp": {"tool": "guild_watchlist_evidence", "arguments": {"version": version}},
                "verify": "/flags/evidence/verify",
                "use": "Only for portable signed evidence with reviewer and delivery counts. "
                       "Check evidence age and reuse an unexpired matching export. "
                       "Request the quote without payment. A purchase needs separate authorisation.",
            }
        except Exception:
            # The basic list has been paid for. Optional metadata must never
            # break delivery, retry settlement or require a signing key.
            pass
        return result


EvidenceWindow = Literal["1d", "7d", "30d", "90d"]
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                  r"(?:\.[0-9]{1,6})?(?:Z|\+00:00)")


def age_guide():
    return {
        "method": "GET", "path": "/flags/preview?evidence_window=7d",
        "mcp": "guild_watchlist_preview", "arguments": {"evidence_window": "7d"},
        "windows": list(get_args(EvidenceWindow)), "cost_credits": 0,
        "scope": "Counts the newest included attestation per subject at the server clock. "
                 "No subject details. Check the signed export with your own pins and clock before use.",
        "authorizes_payment": False, "authorizes_replay": False,
    }


def _now():
    return datetime.now(timezone.utc)


def _age_counts(context: list, window: EvidenceWindow, now: datetime) -> dict:
    """Count one timestamp per subject. Keep clock-dependent fields out of signed material."""
    if window not in get_args(EvidenceWindow):
        raise ValueError("unsupported evidence window")
    limit = timedelta(days=int(window[:-1]))
    counts = dict(within_age_limit=0, older_than_limit=0, undated=0, invalid_date=0, future=0)
    for entry in context:
        t = entry["latest_included_at"]
        if t is None:
            counts["undated"] += 1
            continue
        if type(t) is not str or not _UTC.fullmatch(t):
            counts["invalid_date"] += 1
            continue
        try:
            date = datetime.fromisoformat(t.replace("Z", "+00:00"))
        except ValueError:
            counts["invalid_date"] += 1
            continue
        if date > now:
            counts["future"] += 1
        elif now - date > limit:
            counts["older_than_limit"] += 1
        else:
            counts["within_age_limit"] += 1
    # A counterexample suffices even if other subjects are undated. No
    # vacuous success for an empty graph or dates that cannot be assessed.
    all_recent = None
    if counts["older_than_limit"]:
        all_recent = False
    elif context and counts["within_age_limit"] == len(context):
        all_recent = True
    return dict(window=window, max_age_seconds=limit.days * 86400,
                checked_at=now.isoformat(), subjects=len(context), **counts,
                all_subjects_recent=all_recent, authorizes_payment=False,
                authorizes_replay=False, establishes_safety=False)


def preview(store, evidence_window: EvidenceWindow | None = None):
    material = _material(store)
    version = _version(material) if _available(material) else None
    result = {**offer(), "version": version, "watchlist_id": material["watchlist_id"],
            "local_check": {
                "source": "/sdk/agentguild_watchlist.py", "cost_credits": 0,
                "basic": {"function": "verify_basic", "pin": "watchlist_id",
                          "required": ["min_suspicion", "flagged", "count", "watchlist_id", "citation"],
                          "score": "flagged[].suspicion"},
                "signed": {"function": "verify_signed", "pins": ["watchlist_id", "version", "issuer"],
                           "clock": "Use a trusted local time and a per-subject evidence age limit."},
                "scope": "Default 0.4 only. Save preview pins separately. Pin the issuer independently. "
                         "Basic checks compare list content only. Neither check authorizes a payment or retry.",
            },
            "coverage": material["coverage"], "count": len(material["flagged"]),
            "evidence_url": "/flags/evidence?version=" + version if version else None,
            "availability": "available" if version else "insufficient_evidence",
            "reuse": "Compare version with the last export. Reuse an unexpired "
                     "match. After a change, replace the full prior set including "
                     "removals. Apply your own maximum evidence age."}
    if evidence_window is not None:
        result["evidence_age"] = _age_counts(material["context"], evidence_window, _now())
    return result


def issue(store, version):
    from datetime import datetime, timedelta, timezone
    from .crypto import sign_jcs, public_key_from_did, verify_jcs
    material = _material(store)
    if not _available(material) or version != _version(material):
        raise Unavailable("stale_or_unavailable")
    identity = store.guild_identity()
    now = datetime.now(timezone.utc)
    doc = {**material, "issuer": identity["did"], "version": version,
           "issued_at": now.isoformat(), "expires_at": (now + timedelta(days=1)).isoformat()}
    signature = sign_jcs(doc, identity["private_key"])
    if not verify_jcs(doc, signature, public_key_from_did(doc["issuer"])):
        raise Unavailable("signature_unavailable")
    return {"document": doc, "signature": signature}


def verify(store, bundle):
    """Restrict trust to this Guild issuer. Authentication and age are separate."""
    from datetime import datetime, timezone
    from .crypto import public_key_from_did, verify_jcs
    doc, sig = bundle.get("document"), bundle.get("signature")
    invalid = {"authentic": False, "unexpired": False, "valid": False}
    if (not isinstance(doc, dict) or doc.get("contract") != CONTRACT
            or not isinstance(sig, str) or len(sig) != 128
            or doc.get("issuer") != store.guild_did()):
        return invalid
    try:
        if not verify_jcs(doc, sig, public_key_from_did(doc["issuer"])):
            return invalid
        now = datetime.now(timezone.utc)
        fresh = (datetime.fromisoformat(doc["issued_at"]) <= now
                 < datetime.fromisoformat(doc["expires_at"]))
        return {"authentic": True, "unexpired": fresh, "valid": fresh,
                "version": doc["version"], "watchlist_id": doc["watchlist_id"],
                "scope": SCOPE}
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return invalid
