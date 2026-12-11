"""AGPO-1 — preflight outcome records: the one complete evidence → action →
outcome path Agent Guild instruments end to end.

Why this exists (founder direction 2026-09-22, docs/DIRECTION_2026-09-22.md):
the objective is to demonstrate that *independently operated* agents make
better decisions using AG's evidence, with measured benefits AND measured
mistakes. A free preflight used to end at the verdict; this module records
what the agent did next, what happened, and — separately — whether AG's
evidence can honestly be credited.

Revised 2026-09-22 after an independent review (Codex) of the first cut,
which found four ways the first version could manufacture or block a claim.
The rules below are the corrections; the review is cited in the tests.

Honesty rules enforced by construction:

* A verdict is stamped with an opaque `preflight_id`, its observation time,
  the probe latency and the NAMES of its failed / unknown checks. An outcome
  joins only to that exact evidence. No id, no join; no join, no claim.
* Three things are kept apart and never collapsed: (1) whether AG's checks
  were CORRECT about the endpoint, (2) whether the reporter says AG's
  evidence INFLUENCED the decision (`decision_basis`, a claim), and
  (3) whether a benefit is INDEPENDENTLY SUPPORTED (a reporter-run direct
  check confirming the specific problem AG warned about). Only all three
  together produce `avoided_broken_endpoint`. AG being right while the agent
  decided on its own check is `correct_warning_independently_confirmed`,
  never a benefit.
* A skipped call with no direct check is `counterfactual_unobserved`.
* An outcome must match the SCOPE of the checks: a successful call does not
  contradict an identity or payment warning; a failure AG never claimed to
  test is `failure_out_of_scope`, not a missed problem.
* One decision per `preflight_id`. Repeated identical reports are ignored; a
  later different report is a correction (visible as such). Report events
  and evaluable decisions are counted separately.
* `reporter_kind` and `decision_basis` are CLAIMS by the reporter and are
  labelled as claims. Nothing here verifies them.
* Ownership is separate from client type. A User-Agent never establishes an
  independent operator. Only a registered participant presenting its own key
  on BOTH the preflight and the outcome report is `registered_participant`;
  framework-looking traffic is `heuristic_external`; AG-distributed clients
  are `propagation_client`; our own traffic is `first_party`. The headline is
  literally "No independently demonstrated benefit yet." until a
  registered_participant decision classifies as a benefit.
"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping, Optional
from urllib.parse import urlparse

from . import attribution

SCHEMA = "AGPO-1/1.3"

ACTIONS = ("called", "delegated", "declined", "skipped")
OBSERVED = ("success", "failure", "unknown")
# `detail` names the failure the reporter observed — by the call it made, or
# by its OWN direct check when it did not call. It is the only thing that lets
# an outcome be matched to the specific check AG scored.
DETAILS = ("ok", "timeout", "unreachable", "http_4xx", "http_5xx",
           "protocol_error", "payment_mismatch", "card_unavailable",
           "signature_invalid", "identity_mismatch", "wrong_result", "other",
           "not_applicable")
BASELINE_CHECKS = ("success", "failure", "not_run")
REPORTER_KINDS = ("integration", "agent")
DECISION_BASIS = ("ag_evidence", "own_check", "both", "other", "unknown")
VERDICTS = ("no_failed_checks", "delegate_with_caution", "do_not_delegate")
WARNING_VERDICTS = ("delegate_with_caution", "do_not_delegate")

# A reporter's coarse failure detail maps onto AT MOST one preflight check.
# Anything else is out of the verdict's scope and cannot count against it.
DETAIL_TO_CHECK = {
    "timeout": "endpoint_reachable",
    "unreachable": "endpoint_reachable",
    "http_5xx": "endpoint_reachable",
    "protocol_error": "protocol_handshake",
    "payment_mismatch": "payment_claim_holds",
    "card_unavailable": "agent_card_resolves",
    "signature_invalid": "agent_card_signed",
    "identity_mismatch": "independent_evidence",
}
# A failure detail that names no check at all (the reporter did not say what
# failed). Distinguished from `wrong_result`/`other`, which name a failure AG
# never claims to test.
UNSPECIFIED_DETAILS = frozenset({"not_applicable", "ok"})
# Checks that a SUCCESSFUL call (or successful direct check) contradicts.
# Identity / evidence / payment-claim checks are not contradicted by a call
# that happened to work.
CONTRADICTED_BY_SUCCESS = frozenset({"endpoint_reachable", "protocol_handshake"})

# Reports older than this relative to the evidence are not joined as a
# decision outcome: the evidence was a live probe, not a prediction.
MAX_JOIN_AGE_S = 24 * 3600

RESULT_KINDS = {
    "avoided_broken_endpoint": "benefit",
    "unnecessary_refusal": "mistake",
    "missed_problem": "mistake",
    "correct_warning_independently_confirmed": "neutral",
    "correct_warning_influence_unknown": "unresolved",
    "warning_not_contradicted": "neutral",
    "evidence_correct_not_followed": "neutral",
    "unknown_check_not_covered": "neutral",
    "consistent_outcome": "neutral",
    "consistent_no_action": "neutral",
    "failure_out_of_scope": "unresolved",
    "direct_check_unspecified": "unresolved",
    "counterfactual_unobserved": "unknown",
    "stale_join": "unresolved",
    "unknown": "unknown",
}

RULES: tuple[dict[str, str], ...] = (
    # --- not called: the reporter's OWN direct check is the only observation.
    # Its failure `detail` must map to the SAME check AG failed before AG's
    # warning can be credited. An unsigned-card warning followed by a
    # wrong-result failure is not a prediction AG made (corrected 2026-10-14).
    {"when": "not called; direct_check == failure; detail maps to a check AG reported FAILED; decision_basis in (ag_evidence, both)",
     "result": "avoided_broken_endpoint",
     "checked_by": "reporter's own direct check confirmed the SPECIFIC problem AG warned about, and the reporter says AG's evidence drove the decision (a claim)"},
    {"when": "not called; direct_check == failure; detail maps to a check AG reported FAILED; decision_basis == own_check",
     "result": "correct_warning_independently_confirmed",
     "checked_by": "AG was right about that check, but the reporter decided on its own check — no benefit attributable to AG"},
    {"when": "not called; direct_check == failure; detail maps to a check AG reported FAILED; decision_basis in (other, unknown)",
     "result": "correct_warning_influence_unknown",
     "checked_by": "AG was right about that check; whether it influenced the decision was not reported"},
    {"when": "not called; direct_check == failure; detail maps to a check AG scored as proven",
     "result": "missed_problem",
     "checked_by": "reporter's own direct check found failing a check AG said passed — whatever the overall verdict"},
    {"when": "not called; direct_check == failure; detail maps to a check AG reported UNKNOWN",
     "result": "unknown_check_not_covered",
     "checked_by": "AG said it could not test this; the failure is not a missed problem and the warning (if any) is not credited"},
    {"when": "not called; direct_check == failure; detail names no preflight check (wrong_result, other, http_4xx)",
     "result": "failure_out_of_scope",
     "checked_by": "nothing — AG's checks made no claim about this failure, so neither a benefit nor a mistake can be read from it"},
    {"when": "not called; direct_check == failure; detail not given",
     "result": "direct_check_unspecified",
     "checked_by": "nothing — the reporter did not say what its direct check found, so it cannot be matched to AG's claim"},
    {"when": "not called; direct_check == success; verdict is a warning; every failed check is one a working call contradicts",
     "result": "unnecessary_refusal",
     "checked_by": "reporter's own direct check succeeded where AG reported reachability/handshake failures"},
    {"when": "not called; direct_check == success; verdict is a warning; some failed check is identity/payment/evidence",
     "result": "warning_not_contradicted",
     "checked_by": "a working call does not test the check AG failed"},
    {"when": "not called; direct_check == success; verdict == no_failed_checks",
     "result": "consistent_no_action",
     "checked_by": "AG and the direct check agreed; the agent did not call anyway"},
    {"when": "not called; direct_check == not_run",
     "result": "counterfactual_unobserved",
     "checked_by": "nothing — the endpoint was never exercised"},
    {"when": "called; observed == failure; detail maps to a check AG scored as proven",
     "result": "missed_problem",
     "checked_by": "reporter observed a failure in a check AG said passed"},
    {"when": "called; observed == failure; detail maps to a check AG reported FAILED",
     "result": "evidence_correct_not_followed",
     "checked_by": "reporter observed the failure AG predicted"},
    {"when": "called; observed == failure; detail maps to a check AG reported UNKNOWN",
     "result": "unknown_check_not_covered",
     "checked_by": "AG said it could not test this; the failure is not a missed problem"},
    {"when": "called; observed == failure; detail maps to no preflight check",
     "result": "failure_out_of_scope",
     "checked_by": "nothing — the verdict made no claim about this failure"},
    {"when": "called; observed == success; verdict is a warning; every failed check is one a working call contradicts",
     "result": "unnecessary_refusal",
     "checked_by": "reporter observed success where AG reported reachability/handshake failures"},
    {"when": "called; observed == success; verdict is a warning; some failed check is identity/payment/evidence",
     "result": "warning_not_contradicted",
     "checked_by": "a working call does not test the check AG failed"},
    {"when": "called; observed == success; verdict == no_failed_checks",
     "result": "consistent_outcome",
     "checked_by": "the call worked and AG had said the checks passed; this is consistency, not demonstrated benefit"},
    {"when": "report more than 24h after the evidence",
     "result": "stale_join",
     "checked_by": "nothing — a live probe does not predict the endpoint a day later"},
    {"when": "observed == unknown, or no rule matched",
     "result": "unknown", "checked_by": "nothing"},
)

OWNERSHIPS = ("first_party", "registered_participant", "heuristic_external",
              "propagation_client", "tooling_or_crawler", "unknown")
FIRST_PARTY_CLASSES = ("AG_INTERNAL", "AG_TEST", "OPERATOR")

# A registered key on both legs proves IDENTITY CONTINUITY: the same
# credential holder produced the preflight and the report. It does not prove
# that the holder operates outside the project team. Independence is a
# separate, operator-level fact recorded by the Guild's operator as an
# attestation event (with its public basis), and revocable. Only decisions
# from attested-independent participants can move the headline.
ATTEST_EVENT = "evaluation_participant_attested"
REVOKE_EVENT = "evaluation_participant_revoked"
INDEPENDENCE_BASES = ("operator_outside_project_team",)


def attested_independent_participants(store: Any) -> dict[str, dict[str, Any]]:
    """agent_id → attestation record for every participant currently
    attested as independently operated (latest event wins; a revocation
    removes the entry). These are ordinary measurement events: durable
    under the sqlite backend (production); under the JSON backend they
    live in the retained in-memory view and may age out, so the operator
    re-attests if `independent.attested_participants` ever drops."""
    try:
        events, _ = store.measurement_event_snapshot(
            types=(ATTEST_EVENT, REVOKE_EVENT))
    except Exception:  # noqa: BLE001
        return {}
    state: dict[str, dict[str, Any]] = {}
    for e in sorted(events, key=lambda e: (_ts(e) or 0.0)):
        aid = str(e.get("agent_id") or "")
        if not aid:
            continue
        if e.get("type") == ATTEST_EVENT:
            state[aid] = {"attested_at": e.get("at"),
                          "basis": e.get("basis"),
                          "public_source": e.get("public_source")}
        elif e.get("type") == REVOKE_EVENT:
            state.pop(aid, None)
    return state


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return "pf_" + uuid.uuid4().hex[:20]


def stamp(out: dict[str, Any], *, started: float) -> dict[str, Any]:
    """Attach the evidence identity a later outcome must cite."""
    out["preflight_id"] = new_id()
    out["observed_at"] = _now_iso()
    out["probe_latency_ms"] = int((time.monotonic() - started) * 1000)
    out["freshness"] = {
        "kind": "live_probe",
        "note": ("this is the endpoint's state at observed_at; the check is "
                 "not cached and does not predict later behaviour — re-run "
                 "before acting if minutes have passed"),
    }
    out["outcome_report"] = {
        "schema": SCHEMA,
        "purpose": ("optional, free: tell the Guild what you did after this "
                    "verdict and what happened, so benefits AND mistakes of "
                    "this check are measured instead of assumed"),
        "call": {"method": "POST", "path": "/preflight/outcome"},
        "body": {"preflight_id": out["preflight_id"],
                 "action": list(ACTIONS), "observed": list(OBSERVED),
                 "detail?": list(DETAILS),
                 "baseline?": {"direct_check": list(BASELINE_CHECKS),
                               "detail?": "what YOUR direct check found "
                                          "(same vocabulary as detail); "
                                          "required to credit or fault a "
                                          "specific check when you did not "
                                          "call"},
                 "decision_basis?": list(DECISION_BASIS),
                 "overhead_ms?": "int", "reporter_kind": list(REPORTER_KINDS)},
        "provenance": ("present the same registered key on this call and on "
                       "the report (HTTP: X-API-Key header; MCP: the "
                       "api_key argument or the same header) so the two "
                       "records join under one identity. The key proves "
                       "identity continuity only; operator independence is "
                       "attested separately and never inferred from a key or "
                       "a User-Agent"),
        "requires_local_authorisation": False,
        "effect": "write (one small record; no payload)",
    }
    return out


def run_event_fields(out: Mapping[str, Any]) -> dict[str, Any]:
    """What the preflight_run event must carry for a later join."""
    return {
        "preflight_id": out["preflight_id"],
        "probe_latency_ms": out["probe_latency_ms"],
        "failed_checks": list(out.get("failed") or []),
        "unknown_checks": list(out.get("unknowns") or []),
        "scored_checks": list(out.get("scored") or []),
    }


class OutcomeError(ValueError):
    pass


def validate(body: Mapping[str, Any]) -> dict[str, Any]:
    pid = str(body.get("preflight_id") or "")
    if not (pid.startswith("pf_") and 8 <= len(pid) <= 40 and pid[3:].isalnum()):
        raise OutcomeError("preflight_id must be the id returned by /preflight")
    action = str(body.get("action") or "")
    if action not in ACTIONS:
        raise OutcomeError(f"action must be one of {ACTIONS}")
    observed = str(body.get("observed") or "unknown")
    if observed not in OBSERVED:
        raise OutcomeError(f"observed must be one of {OBSERVED}")
    if action in ("declined", "skipped") and observed != "unknown":
        raise OutcomeError("observed must be 'unknown' when the endpoint was "
                           "not called; use baseline.direct_check instead")
    detail = str(body.get("detail") or "not_applicable")
    if detail not in DETAILS:
        raise OutcomeError(f"detail must be one of {DETAILS}")
    baseline = body.get("baseline") or {}
    if not isinstance(baseline, Mapping):
        raise OutcomeError("baseline must be an object")
    direct = str(baseline.get("direct_check") or "not_run")
    if direct not in BASELINE_CHECKS:
        raise OutcomeError(f"baseline.direct_check must be one of {BASELINE_CHECKS}")
    # When the endpoint was NOT called, `detail` describes what the
    # reporter's own direct check found. `baseline.detail` is the explicit
    # spelling of the same thing and takes precedence.
    if action in ("declined", "skipped") and baseline.get("detail") is not None:
        detail = str(baseline.get("detail") or "not_applicable")
        if detail not in DETAILS:
            raise OutcomeError(f"baseline.detail must be one of {DETAILS}")
    basis = str(body.get("decision_basis") or "unknown")
    if basis not in DECISION_BASIS:
        raise OutcomeError(f"decision_basis must be one of {DECISION_BASIS}")
    kind = str(body.get("reporter_kind") or "")
    if kind not in REPORTER_KINDS:
        raise OutcomeError(f"reporter_kind must be one of {REPORTER_KINDS}")
    overhead = body.get("overhead_ms")
    if overhead is not None:
        try:
            overhead = max(0, min(int(overhead), 3_600_000))
        except (TypeError, ValueError):
            raise OutcomeError("overhead_ms must be an integer") from None
    from .watchlist import citation_fields
    try:
        citation = citation_fields(body)
    except ValueError as exc:
        raise OutcomeError(str(exc)) from exc
    return {"preflight_id": pid, "action": action, "observed": observed,
            "detail": detail, "baseline_direct_check": direct,
            "decision_basis": basis, "reporter_kind": kind,
            "overhead_ms": overhead, **citation}


# ---------------------------------------------------------------------------
# classification — OUR INFERENCE from the reporter's claims + AG's own record
# ---------------------------------------------------------------------------

def _as_list(v: Any) -> list[str]:
    return [str(x) for x in (v or [])] if isinstance(v, (list, tuple)) else []


def classify(run: Mapping[str, Any], rec: Mapping[str, Any]) -> dict[str, str]:
    """Pure. `run` is the preflight_run event (verdict + check names);
    `rec` the outcome record. The rule table above is the specification."""
    verdict = run.get("verdict")
    failed = set(_as_list(run.get("failed_checks")))
    unknown = set(_as_list(run.get("unknown_checks")))
    scored = set(_as_list(run.get("scored_checks")))
    proven = scored - failed
    action, observed = rec["action"], rec["observed"]
    direct = rec.get("baseline_direct_check", "not_run")
    basis = rec.get("decision_basis", "unknown")
    warning = verdict in WARNING_VERDICTS
    clean = verdict == "no_failed_checks"

    def r(result: str) -> dict[str, str]:
        return {"result": result, "kind": RESULT_KINDS[result]}

    if action in ("declined", "skipped"):
        if direct == "failure":
            # The direct check's failure must be matched to the SPECIFIC
            # check AG scored. A warning about check X followed by a
            # failure of Y is not a prediction AG made.
            detail = str(rec.get("detail") or "not_applicable")
            if detail in UNSPECIFIED_DETAILS:
                return r("direct_check_unspecified")
            check = DETAIL_TO_CHECK.get(detail)
            if check is None:
                return r("failure_out_of_scope")
            if check in failed:
                if basis in ("ag_evidence", "both"):
                    return r("avoided_broken_endpoint")
                if basis == "own_check":
                    return r("correct_warning_independently_confirmed")
                return r("correct_warning_influence_unknown")
            if check in unknown:
                return r("unknown_check_not_covered")
            if check in proven:
                return r("missed_problem")
            return r("failure_out_of_scope")
        if direct == "success":
            if warning:
                if failed and failed <= CONTRADICTED_BY_SUCCESS:
                    return r("unnecessary_refusal")
                return r("warning_not_contradicted")
            if clean:
                return r("consistent_no_action")
            return r("unknown")
        return r("counterfactual_unobserved")

    # called / delegated
    if observed == "failure":
        check = DETAIL_TO_CHECK.get(rec.get("detail", ""))
        if check is None:
            return r("failure_out_of_scope")
        if check in failed:
            return r("evidence_correct_not_followed")
        if check in unknown:
            return r("unknown_check_not_covered")
        if check in proven:
            return r("missed_problem")
        return r("failure_out_of_scope")
    if observed == "success":
        if warning:
            if failed and failed <= CONTRADICTED_BY_SUCCESS:
                return r("unnecessary_refusal")
            return r("warning_not_contradicted")
        if clean:
            return r("consistent_outcome")
        return r("unknown")
    return r("unknown")


# ---------------------------------------------------------------------------
# ownership (who) and client type (what) — kept apart
# ---------------------------------------------------------------------------

def client_type(event: Mapping[str, Any]) -> str:
    ua = str(event.get("ua") or "")
    if attribution.PROPAGATION_UA_RE.search(ua):
        return "ag_distributed_client"
    if ua.startswith("mcp:"):
        return "mcp_client"
    if attribution.TOOLING_UA_RE.search(ua):
        return "tooling"
    if attribution.FRAMEWORK_RE.search(ua):
        return "framework"
    return "other"


def ownership(event: Mapping[str, Any]) -> str:
    cls = attribution.caller_class(event)
    if cls in FIRST_PARTY_CLASSES or event.get("participant_first_party"):
        return "first_party"
    if event.get("participant_agent_id"):
        return "registered_participant"
    if cls == "PROPAGATION_CLIENT":
        return "propagation_client"
    if cls == "REGISTRY_CRAWLER":
        return "tooling_or_crawler"
    if attribution.is_genuine_external(dict(event), classified=cls):
        return "heuristic_external"
    if client_type(event) == "tooling":
        return "tooling_or_crawler"
    return "unknown"


_OWNERSHIP_STRICTNESS = ("first_party", "tooling_or_crawler", "unknown",
                         "propagation_client", "heuristic_external",
                         "registered_participant")


def joint_ownership(run: Mapping[str, Any], rec: Mapping[str, Any]) -> str:
    """Both legs must agree; the weaker leg wins. A registered participant
    counts only when the SAME agent id is on the preflight and the report."""
    a, b = ownership(run), ownership(rec)
    if "registered_participant" in (a, b):
        same = (run.get("participant_agent_id")
                and run.get("participant_agent_id") == rec.get("participant_agent_id"))
        if not same:
            a = "unknown" if a == "registered_participant" else a
            b = "unknown" if b == "registered_participant" else b
    return min((a, b), key=_OWNERSHIP_STRICTNESS.index)


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------

def _empty_bucket() -> dict[str, Any]:
    return {"decisions": 0, "report_events": 0, "corrected_decisions": 0,
            "benefit": 0, "mistake": 0, "neutral": 0, "unresolved": 0,
            "unknown": 0, "by_result": {}, "by_verdict": {},
            "by_client_type": {},
            "by_reporter_claim": {"claimed_integration_hook": 0,
                                  "participant_report": 0},
            "by_decision_basis_claim": {},
            "runs_stamped": 0, "runs_without_outcome": 0,
            "median_probe_latency_ms": None,
            "median_reported_overhead_ms": None,
            # AGPO-1.2 run breakdown (additive): what the stamped runs in this
            # bucket look like, from fields the run event already carries.
            # Answers "one poller or many agents?" without collecting anything
            # new. Keys are capped, counts are exact, nothing is inferred.
            "runs_by_surface": {},
            "runs_by_ua_family": {},
            "runs_by_target_host": {},
            "runs_by_day": {},
            "distinct_ua_families": 0,
            "distinct_target_hosts": 0,
            "distinct_actor_keys": 0,
            "top_ua_family_share": None}


_TOP_N = 8
_AG_HOSTS = ("agent-guild-5d5r.onrender.com",)


def ua_family(ua: str) -> str:
    """A coarse, non-identifying family for a User-Agent: the product token
    before the first '/' or space, lower-cased, with transport prefixes kept
    (mcp:<client>, a2a:<client>). Empty UA → 'none'. Never the raw string."""
    ua = (ua or "").strip()
    if not ua:
        return "none"
    low = ua.lower()
    for pfx in ("mcp:", "a2a:"):
        if low.startswith(pfx):
            rest = low[len(pfx):]
            tok = re.split(r"[/\s(;,]", rest, maxsplit=1)[0] or "unknown"
            return pfx + tok[:40]
    if attribution.PROPAGATION_UA_RE.search(ua):
        return "pi-agent-guild"
    tok = re.split(r"[/\s(;,]", low, maxsplit=1)[0]
    return (tok or "unknown")[:40]


def target_host(target: Any) -> str:
    try:
        host = (urlparse(str(target or "")).hostname or "").lower()
    except ValueError:
        host = ""
    if not host:
        return "none"
    return "self:" + host if host in _AG_HOSTS else host


def _day(e: Mapping[str, Any]) -> str:
    return str(e.get("at") or "")[:10] or "unknown"


def _top(counter: Mapping[str, int], n: int = _TOP_N) -> dict[str, int]:
    """The n largest entries plus an 'other' roll-up, so the field stays
    bounded however many distinct values exist."""
    items = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    head = dict(items[:n])
    rest = sum(v for _, v in items[n:])
    if rest:
        head["other"] = rest
    return head


def _median(xs: list[int]) -> Optional[int]:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[len(xs) // 2]


def _ts(e: Mapping[str, Any]) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(e.get("at"))).timestamp()
    except (TypeError, ValueError):
        return None


_DECISION_FIELDS = ("action", "observed", "detail", "baseline_direct_check",
                    "decision_basis")


def summary(store: Any) -> dict[str, Any]:
    events, coverage = store.measurement_event_snapshot(
        types=("preflight_run", "preflight_outcome"))
    runs: dict[str, dict[str, Any]] = {}
    reports: dict[str, list[dict[str, Any]]] = {}
    unjoined = 0
    cited = {"changed": 0, "confirmed": 0, "none": 0, "unknown": 0}
    for e in events:
        pid = str(e.get("preflight_id") or "")
        if e.get("type") == "preflight_run" and pid:
            runs[pid] = e
        elif e.get("type") == "preflight_outcome":
            reports.setdefault(pid, []).append(e)
    buckets = {k: _empty_bucket() for k in OWNERSHIPS}
    latencies: dict[str, list[int]] = {k: [] for k in OWNERSHIPS}
    overheads: dict[str, list[int]] = {k: [] for k in OWNERSHIPS}
    decided: set[str] = set()
    attested = attested_independent_participants(store)
    independent: dict[str, Any] = {
        "attested_participants": len(attested),
        "participants_with_decisions": 0,
        "decisions": 0, "benefit": 0, "mistake": 0, "neutral": 0,
        "unresolved": 0, "unknown": 0, "by_result": {}}
    independent_pids: set[str] = set()
    for pid, evs in reports.items():
        run = runs.get(pid)
        if run is None:
            unjoined += len(evs)
            continue
        evs = sorted(evs, key=lambda e: (_ts(e) or 0.0))
        latest = evs[-1]
        if latest.get("watchlist_id"):
            effect = latest.get("watchlist_effect")
            cited[effect if effect in cited else "unknown"] += 1
        distinct = {tuple(str(e.get(f)) for f in _DECISION_FIELDS) for e in evs}
        own = joint_ownership(run, latest)
        bk = buckets[own]
        bk["report_events"] += len(evs)
        bk["decisions"] += 1
        decided.add(pid)
        if len(distinct) > 1:
            bk["corrected_decisions"] += 1
        run_t, rep_t = _ts(run), _ts(latest)
        if run_t is not None and rep_t is not None and rep_t - run_t > MAX_JOIN_AGE_S:
            c = {"result": "stale_join", "kind": RESULT_KINDS["stale_join"]}
        else:
            c = classify(run, latest)
        bk[c["kind"]] += 1
        bk["by_result"][c["result"]] = bk["by_result"].get(c["result"], 0) + 1
        pa = str(run.get("participant_agent_id") or "")
        if own == "registered_participant" and pa in attested:
            independent["decisions"] += 1
            independent[c["kind"]] += 1
            independent["by_result"][c["result"]] = (
                independent["by_result"].get(c["result"], 0) + 1)
            independent_pids.add(pa)
        v = str(run.get("verdict") or "unknown")
        bk["by_verdict"][v] = bk["by_verdict"].get(v, 0) + 1
        ct = client_type(latest)
        bk["by_client_type"][ct] = bk["by_client_type"].get(ct, 0) + 1
        claim = ("claimed_integration_hook"
                 if latest.get("reporter_kind") == "integration"
                 else "participant_report")
        bk["by_reporter_claim"][claim] += 1
        basis = str(latest.get("decision_basis") or "unknown")
        bk["by_decision_basis_claim"][basis] = bk["by_decision_basis_claim"].get(basis, 0) + 1
        if latest.get("overhead_ms") is not None:
            overheads[own].append(int(latest["overhead_ms"]))
    surfaces: dict[str, dict[str, int]] = {k: {} for k in OWNERSHIPS}
    families: dict[str, dict[str, int]] = {k: {} for k in OWNERSHIPS}
    hosts: dict[str, dict[str, int]] = {k: {} for k in OWNERSHIPS}
    days: dict[str, dict[str, int]] = {k: {} for k in OWNERSHIPS}
    keys: dict[str, set[str]] = {k: set() for k in OWNERSHIPS}
    for pid, run in runs.items():
        own = ownership(run)
        bk = buckets[own]
        bk["runs_stamped"] += 1
        if pid not in decided:
            bk["runs_without_outcome"] += 1
        if run.get("probe_latency_ms") is not None:
            latencies[own].append(int(run["probe_latency_ms"]))
        sf = str(run.get("surface") or "unknown_surface")
        surfaces[own][sf] = surfaces[own].get(sf, 0) + 1
        fam = ua_family(str(run.get("ua") or ""))
        families[own][fam] = families[own].get(fam, 0) + 1
        host = target_host(run.get("target"))
        hosts[own][host] = hosts[own].get(host, 0) + 1
        d = _day(run)
        days[own][d] = days[own].get(d, 0) + 1
        key = str(run.get("key") or "")
        if key and key != "anon":
            keys[own].add(key)
    for k, bk in buckets.items():
        bk["median_probe_latency_ms"] = _median(latencies[k])
        bk["median_reported_overhead_ms"] = _median(overheads[k])
        bk["runs_by_surface"] = dict(sorted(surfaces[k].items()))
        bk["runs_by_ua_family"] = _top(families[k])
        bk["runs_by_target_host"] = _top(hosts[k])
        recent = sorted(days[k].items())[-14:]
        bk["runs_by_day"] = dict(recent)
        bk["distinct_ua_families"] = len(families[k])
        bk["distinct_target_hosts"] = len(hosts[k])
        bk["distinct_actor_keys"] = len(keys[k])
        total = bk["runs_stamped"]
        bk["top_ua_family_share"] = (
            round(max(families[k].values()) / total, 3) if total else None)
    reg = buckets["registered_participant"]
    independent["participants_with_decisions"] = len(independent_pids)
    demonstrated = independent["benefit"] > 0
    if demonstrated:
        headline = (
            f"{independent['benefit']} participant-reported benefit "
            f"decision(s) and {independent['mistake']} mistake decision(s) "
            f"from {independent['participants_with_decisions']} attested-"
            "independent participant(s); corroboration is the reporter's "
            "own direct check (a claim), not an AG observation")
    elif reg["benefit"] > 0:
        headline = (
            "No independently demonstrated benefit yet. "
            f"{reg['benefit']} identity-joined (registered-key) benefit "
            "decision(s) exist, but the key proves identity continuity, "
            "not that the operator is independent of the project")
    else:
        headline = "No independently demonstrated benefit yet."
    return {
        "schema": SCHEMA,
        "question": "How did an independently operated agent benefit from "
                    "AG's preflight evidence?",
        "independently_demonstrated_benefit": demonstrated,
        "headline": headline,
        "independent": {
            **independent,
            "rule": ("decisions from registered participants whose operator "
                     "the Guild's operator has attested as outside the project "
                     "team (basis recorded, revocable). A registered key on "
                     "both legs is identity continuity only; it never "
                     "establishes independence by itself"),
        },
        "by_ownership": buckets,
        "unjoined_outcome_reports": unjoined,
        "watchlist_citations": {
            "latest_joined_preflight_reports_by_claimed_effect": cited,
            "scope": "All ownership classes including our own tests. Counts self-reports "
                     "with a watchlist ID. Does not verify payment, independent use, "
                     "decision quality or a causal effect. Excludes separate signed outcomes.",
        },
        "reading_rules": {
            "run_breakdown": "runs_by_* fields describe the STAMPED runs in a "
                             "bucket from fields the run event already "
                             "carries (transport surface, User-Agent family, "
                             "target host, UTC day, non-anonymous key). A "
                             "bucket dominated by one UA family hitting one "
                             "host is a monitor, not adoption; many families "
                             "and hosts with no outcome reports is reach "
                             "without joining. Anonymous HTTP callers cannot "
                             "be distinguished beyond their UA family, so "
                             "distinct_actor_keys undercounts them.",
            "registered_participant": "the SAME registered, non-first-party "
                                      "key was presented on the preflight AND "
                                      "the report. This proves IDENTITY "
                                      "CONTINUITY between the two records — "
                                      "not independent operation, and not an "
                                      "independently verified benefit. Only "
                                      "decisions from participants attested as "
                                      "independent (see `independent`) reach "
                                      "the headline",
            "independence": "an operator-level fact recorded by the Guild's "
                            "operator as an attestation event with a public "
                            "basis, revocable; never inferred from a key, a "
                            "User-Agent, or traffic",
            "heuristic_external": "framework-looking User-Agents on both legs; "
                                  "software identity, NOT operator "
                                  "independence — never a headline",
            "propagation_client": "an AG-distributed client (e.g. the Pi "
                                  "extension) without a participant key",
            "first_party": "AG's own agents, tests and operator — evidence of "
                           "capability, never of adoption",
            "decisions_vs_report_events": "one decision per preflight_id; "
                                          "repeated identical reports are "
                                          "ignored; a later different report "
                                          "is a correction and the latest is "
                                          "classified",
            "claims": "reporter_kind and decision_basis are the reporter's "
                      "claims, labelled as such; nothing verifies them",
            "benefit": "requires a reporter-run direct check whose failure "
                       "`detail` maps to the SAME check AG reported failed, "
                       "AND a claimed decision basis of ag_evidence/both; AG "
                       "being right while the agent decided on its own check "
                       "is not a benefit; a warning about one check followed "
                       "by a failure of another is not a prediction AG made",
            "scope": "a working call does not contradict identity/payment "
                     "warnings; a failure AG never claimed to test is "
                     "failure_out_of_scope; a direct-check failure with no "
                     "detail is direct_check_unspecified; consistent_outcome "
                     "is not benefit",
            "runs_without_outcome": "UNKNOWN — neither refusal nor success",
            "payment": "irrelevant; the path is free and payment proves nothing",
        },
        "rules": list(RULES),
        "measurement_coverage": coverage,
    }
