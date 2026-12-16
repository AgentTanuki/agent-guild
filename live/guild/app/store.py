"""In-memory store with JSON-file persistence — v0.2.

Local-first: no database required. Set GUILD_DATA to choose the file. Holds
agents (including custodial private keys + api keys — local trust service),
**task receipts**, and attestations. Reputation is computed on demand from
evidence-weighted attestations: an attestation that references a real task
receipt (with a deliverable hash, a payment, and/or a stake) counts far more
than a bare assertion. No blockchain, no real money — payment and stake are
simulated values that drive the weighting.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import secrets
import statistics
import sys
import threading
import time
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

from .crypto import (generate_keypair, did_from_public_key, canonicalize,
                     sign_jcs)
from . import coordination
from . import evidence_semantics
from . import reachability as _reach
from .reachability import reachability_fields, url_policy_check
from . import credentials as creds
from .vc import issue_credential, verify_credential, issue_passport
from .reputation import score, AttRecord, AgentScore, ScoringResult
from .billing import (
    FREE_CREDITS, InsufficientCredits, UnknownAccount,
    REFERRAL_REWARD_CREDITS, REFERRAL_REWARD_CAP, CREDIT_USD,
    REFERRAL_MIN_ACCEPTED_RECEIPTS, REFERRAL_MIN_PAID_READS,
    settlement_fee, settlement_fee_bps,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iso_age_seconds(ts: Optional[str]) -> float:
    """Seconds since an ISO timestamp; +inf if absent/unparseable (never
    suppress on bad data — fail toward recording)."""
    if not ts:
        return float("inf")
    try:
        return (datetime.now(timezone.utc)
                - datetime.fromisoformat(ts)).total_seconds()
    except (ValueError, TypeError):
        return float("inf")


# The serving cache is deliberately bounded; the SQLite event table is the
# durable history.  Named constants let the retention invariant be exercised
# with small fixtures instead of writing 50,001 rows in every regression.
EVENT_RETENTION_TRIGGER = 50000
EVENT_RETENTION_TARGET = 25000

# The signed discovery census is a complete durable-history reduction, not a
# request-time counter.  Keep its fully replayable snapshot in the existing
# durable swarm_state KV so serving it never rescans a six-figure event table.
DISCOVERY_REACH_CACHE_KEY = "discovery_reach_cache"
DISCOVERY_REACH_CACHE_VERSION = 1


class DiscoveryReachSnapshotUnavailable(ValueError):
    """A warm census is missing, or a caller requested an older snapshot."""

    def __init__(self, *, requested_snapshot_events: Optional[int],
                 available_snapshot_events: Optional[int]):
        self.requested_snapshot_events = requested_snapshot_events
        self.available_snapshot_events = available_snapshot_events
        super().__init__("discovery reach snapshot is unavailable")


# Keepalive event dedup window (seconds). Agents that re-declare the SAME
# endpoint on a timer (e.g. the market worker re-verifies every ~2 min so
# /check freshness never goes stale) were emitting an endpoint_declared +
# endpoint_verification pair per tick — ~1,440 journal events/day from ONE
# well-behaved worker, drowning the external-only recent window that the
# external watch reads (241 of the last 250 events on 2026-07-14). Within this
# rolling window an unchanged endpoint re-verified with an unchanged outcome
# records NO new events; the reachability record and freshness timestamps
# still update on every call. Endpoint changes, status transitions, and plain
# (verify=False) declarations ALWAYS record. No state transition is ever
# hidden — only literal repeats are elided.
KEEPALIVE_EVENT_WINDOW_S = float(
    os.environ.get("GUILD_KEEPALIVE_EVENT_WINDOW_S", "21600"))

# A public caller may refresh the Guild's observation of an ALREADY declared
# endpoint, but cannot choose or change that endpoint. Persist the cooldown on
# the agent so a fleet of callers (or multiple web workers) cannot turn this
# utility into an outbound probe amplifier. A short lease prevents concurrent
# probes without making a crashed process suppress refreshes for the full
# cooldown.
PUBLIC_ENDPOINT_REFRESH_COOLDOWN_S = max(300.0, min(
    float(os.environ.get("GUILD_PUBLIC_ENDPOINT_REFRESH_COOLDOWN_S", "43200")),
    86400.0))
PUBLIC_ENDPOINT_REFRESH_LEASE_S = max(30.0, _reach.PROBE_TIMEOUT_S * 4)


def endpoint_fingerprint(endpoint: Optional[str]) -> Optional[str]:
    """Stable fingerprint of a routed endpoint URL. Carried in both the AGD-1
    decision and the routing gate so a delegation gateway can assert the two
    concern the SAME destination and reject endpoint substitution."""
    if not endpoint:
        return None
    return "sha256:" + hashlib.sha256(str(endpoint).encode("utf-8")).hexdigest()


# --- evidence weighting -----------------------------------------------------
# An attestation's influence is governed by the evidence behind it. These are
# the only places "a real transaction happened" enters the score.
W_UNBACKED = 0.15   # a signed assertion with no task receipt — barely counts
W_RECEIPT = 0.55    # references a real task receipt (deliverable hash present)
W_PAYMENT_BONUS = 0.30  # the task carried a (simulated) payment
W_STAKE_BONUS = 0.15    # the issuer staked reputation on the claim
W_DISPUTED = 0.5    # multiplier if the receipt's outcome was disputed

# Task-metadata keys that are trusted EVIDENCE STAMPS, written only by the
# store's internal flows (worker-authenticated receipts, escrow settlement,
# Guild-observed invocations). Stripped from any client-supplied metadata so a
# requester can never elevate its own record's provenance (prov-v2 invariant).
TRUSTED_TASK_META_KEYS = (
    "receipt_auth", "settlement", "guild_observed_invocation", "a2a_attempt_id",
    "independent_outcome_verification", "outcome_claimant_role",
    "outcome_phase", "outcome_reason_code", "outcome_signature_contract",
    "worker_receipt_auth", "worker_receipt_hash", "grade_auth",
)


class CanonicalWriteRefused(RuntimeError):
    """Base class for a canonical commitment this process REFUSED to make.

    Raised instead of writing when the durable state a canonical write would be
    built on cannot be trusted. These are deliberately loud: a checkpoint is
    pinned by third parties and cited by passports, so 'publish something and
    sort it out later' is not an available failure mode. Mapped to HTTP 409 by
    the API — a conflict the caller should retry after the state settles, never
    a silent success."""

    code = "canonical_write_refused"


class StaleDurableStateError(CanonicalWriteRefused):
    """The authoritative store is BEHIND state this process already observed."""

    code = "stale_durable_state"


class CheckpointForkError(CanonicalWriteRefused):
    """The next checkpoint index is already published — writing would fork the
    canonical feed by replacing a commitment a third party may already hold."""

    code = "checkpoint_fork_refused"


class MalformedCheckpointEntryError(CanonicalWriteRefused):
    """A feed entry does not have a well-formed canonical index.

    A checkpoint index is an ordinal a third party cites. It must be an actual
    non-negative integer — not missing, not negative, not a bool, not a float,
    not a numeric string. Everything downstream (ordering, gap detection,
    predecessor linking, inclusion proofs) assumes that, and `int()` coercion
    quietly manufactured it: `int(-1)`, `int(True)`, `int(2.7)` and
    `int("3")` all succeed, so a malformed entry could present itself as a
    usable position. `index: -1` and a MISSING index were the reachable cases —
    both collapse to the same sentinel the code uses for "empty feed", so a
    publish appended index 0 and linked it to the malformed entry."""

    code = "malformed_checkpoint_entry"


class CanonicalFloorRegressionError(CanonicalWriteRefused):
    """The durable canonical view is BELOW a floor we can independently prove
    was already published (persisted high-water mark, the image-pinned
    checkpoint, or an operator-pinned floor).

    This is the COLD-INSTANCE case the relative staleness guard cannot see.
    On 2026-07-31 and again on 2026-08-01 the first publish after a cold start
    returned index 14 / ledger_length 834 while the authoritative feed head was
    17 / 840. The earlier hardening compared the DURABLE view against this
    PROCESS'S in-memory view — but on a cold boot both are hydrated from the
    same stale source, so they agree with each other and the guard never fires.
    Agreement between two copies of the same stale state is not freshness.

    The floor fixes that by being EXTERNAL to the state being validated: it
    survives an empty/rebuilt database because it is carried by the image
    (docs/checkpoints/latest.json), by an operator pin, and by a monotonic
    high-water mark that a publish can only ever raise."""

    code = "canonical_floor_regression"


class CheckpointWriteVerificationError(CanonicalWriteRefused):
    """Read-after-write failed: the entry is not durably readable, or read back
    with different bytes than were written."""

    code = "checkpoint_write_unverified"


class Store:
    def __init__(self, path: Optional[str] = None):
        self.path = path or os.environ.get("GUILD_DATA", "")
        self.lock = threading.RLock()
        self._discovery_reach_refresh_lock = threading.Lock()
        self.agents: dict[str, dict[str, Any]] = {}
        self.tasks: dict[str, dict[str, Any]] = {}
        self.attestations: list[dict[str, Any]] = []
        self.accounts: dict[str, dict[str, Any]] = {}     # billing key -> account
        self.billing_log: list[dict[str, Any]] = []       # usage + top-up ledger
        self.events: list[dict[str, Any]] = []            # agent-native instrumentation
        # Exact number of events intentionally omitted from this process's
        # retained tail. SQLite derives it from the authoritative events table
        # at boot. JSON persists it beside the compacted tail, because the
        # omitted prefix is otherwise irrecoverable after a restart.
        self.events_omitted_by_retention: int = 0
        # A lossy JSON→SQLite cutover cannot manufacture complete durable
        # history. Empty means the SQLite table starts at the true beginning;
        # otherwise measurement stays incomplete until the prefix is restored.
        self.event_history_floor: dict[str, Any] = {}
        # MONOTONIC IN-MEMORY MUTATION COUNTER (divergence incident 2026-07-31).
        # Bumped on every recorded event and every published checkpoint. It is
        # stamped on responses (X-Guild-Store-Rev) so an outside observer can
        # PROVE staleness instead of inferring it: a response carrying a LOWER
        # revision than one already seen from the SAME instance id is a stale
        # in-process view; a lower revision across different instance ids is a
        # split-brain read. Never persisted — it identifies a view, not a fact.
        self.revision: int = 0
        self.referrals: list[dict[str, Any]] = []         # agent-to-agent referral edges
        self.health_log: list[dict[str, Any]] = []        # self-evaluation snapshots
        self.identity: dict[str, Any] = {}                 # the Guild's own signing DID
        self.ledger_records: list[dict[str, Any]] = []     # durable, hash-chained VCRs
        self.checkpoints: list[dict[str, Any]] = []        # published, pinnable checkpoints (stage-2)
        self.escrows: dict[str, dict[str, Any]] = {}       # agent-to-agent escrows
        self.guild_revenue: int = 0                        # settlement fees earned (credits)
        self.demand_watches: list[dict[str, Any]] = []     # attributable demand callbacks (Phase 0, G5)
        self.swarm_state: dict[str, Any] = {}              # discovery swarm: counters, actions, referral tokens, kill flag
        # --- autonomous trust index (product-led pivot 2026-07-31) ----------
        # endpoint fingerprint -> index entry. The public product surface: what
        # is out there, and which of it we have actually called. Persisted as
        # kv like swarm_state, so it survives restarts without a schema change.
        self.trust_index: dict[str, dict[str, Any]] = {}
        # watch id -> continuous-monitoring subscription (self-provisioned)
        self.watches: dict[str, dict[str, Any]] = {}
        # experiment key -> bounded reversible experiment state
        self.experiments: dict[str, dict[str, Any]] = {}
        # operation -> credits: RUNTIME price overrides written by the
        # autonomous experiment engine. Durable, so a decision the loop made
        # survives a restart; mirrored into app/pricing at load because the
        # payment gateway prices operations where no Store handle exists.
        self.price_overrides: dict[str, int] = {}
        # machine-market state (app/market.py): signed offers, bonded machine
        # adjudicators, dispute cases — all persisted like swarm_state (kv)
        self.offers: dict[str, dict[str, Any]] = {}
        self.adjudicators: dict[str, dict[str, Any]] = {}
        self.dispute_cases: dict[str, dict[str, Any]] = {}
        # journal of failed settlement/refund executions: recorded, surfaced,
        # retried by market.sweep() — never swallowed (corrective 2026-07-13)
        self.settlement_failures: dict[str, dict[str, Any]] = {}
        # x402 payment-identifier records (official idempotency extension):
        # id -> {payer, request_hash, payload_fingerprint, status, result…}.
        # Reserved BEFORE settlement and persisted, so a crash between
        # settlement and serving can never charge twice (payments.py).
        self.x402_payment_ids: dict[str, dict[str, Any]] = {}
        # A2A x402 extension v0.1 payment tasks: taskId -> stored quote +
        # lifecycle. Persisted so a settle-then-crash still serves the paid
        # result on re-submission instead of re-charging.
        self.x402_tasks: dict[str, dict[str, Any]] = {}
        # DURABLE demand-dedupe state: "actor|capability" -> last-counted
        # epoch. Replaces the last-500-event scan (which any event flood
        # defeated and which conflated dedupe with instrumentation retention).
        # Pruned opportunistically past the window; survives restarts.
        self.demand_dedupe: dict[str, float] = {}
        # caller-proof nonce replay protection: sha256(did|nonce) -> expiry
        # epoch. Durable so a restart can never re-admit a used proof.
        self.caller_proof_nonces: dict[str, float] = {}
        # DID↔wallet binding credentials (app/walletbinding.py):
        # credential_id -> credential; challenges: nonce -> {did, expires}.
        self.wallet_bindings: dict[str, dict[str, Any]] = {}
        self.wallet_binding_challenges: dict[str, dict[str, Any]] = {}
        # MUTABLE live status for wallet-binding credentials, keyed by
        # credential_id: {status: active|revoked|superseded, timestamps,
        # superseded_by}. Kept SEPARATE from the signed credential documents
        # (immutable after signing) so revocation/supersession never breaks
        # a credential's offline signature. Transitions are one-way.
        self.wallet_binding_status: dict[str, dict[str, Any]] = {}
        # AGSM-1 buyer-owned spend authority. Mandates are keyed state rather
        # than events because each authorization must atomically consume a
        # cumulative cap across threads, processes and restarts.
        self.spend_mandates: dict[str, dict[str, Any]] = {}
        # Privacy-preserving, bounded AGSM-1 falsification observations. The
        # actor is a keyed digest and this collection never stores a raw DID,
        # EOA, payment, payee, or authorization identifier.
        self.spend_mandate_metrics: dict[str, dict[str, Any]] = {}
        # Stable keyed-digest secret for the experiment cohort. Separate from
        # the issuer key so an ordinary signing-key rotation cannot split one
        # payer into two actors. Never returned by an API.
        self.spend_mandate_metric_secret: str = ""
        # Fixed AGSM-1 experiment clock, deliberately outside the autonomous
        # price engine's `experiments` registry so unrelated portfolio metrics
        # can never generate a false promote/kill verdict for this treatment.
        self.spend_mandate_experiment: dict[str, Any] = {}
        # independent externality attestations (app/externality.py):
        # attestation_id -> signed attestation. Re-validated at READ time
        # against the (default-empty) issuer allowlist — storing a document
        # can never by itself create "external" revenue.
        self.externality_attestations: dict[str, dict[str, Any]] = {}
        # per-agent in-band inbox (app/inbox.py): agent_id -> [message].
        # The Guild's ONLY channel to an agent with no inbound endpoint is
        # the agent's own next call — messages wait here until then.
        self.guild_inbox: dict[str, list] = {}
        # AGIR-1 confidential incident drop box. These collections are never
        # exposed through public reads or instrumentation: reports holds the
        # private operator record; dedupe maps canonical hash to first report.
        self.incident_reports: dict[str, dict[str, Any]] = {}
        self.incident_dedupe: dict[str, str] = {}
        self._rep_cache: Optional[ScoringResult] = None
        # Append-only sidecar journal for instrumentation events. record_event
        # is deliberately cheap (no full-store _save on read paths), which used
        # to mean events only hit disk when some unrelated write called _save()
        # — a process restart silently erased every event since the last write
        # (2026-07-06 deploy lost a genuine external agent's entire passport
        # funnel plus two days of retention signals). The journal makes each
        # event durable in O(1): one JSON line per event, replayed on _load,
        # compacted into the main file (and truncated) on every _save.
        self.events_path = (self.path + ".events.jsonl") if self.path else ""
        # --- pluggable persistence backend (GUILD_STORE) --------------------
        # Default "json" = the historical behavior, byte for byte. "sqlite"
        # swaps in a per-entity, write-through, crash-safe backend. Reads still
        # come from the in-memory collections (correct under a single writer);
        # only the persistence path changes.
        self.store_mode = (os.environ.get("GUILD_STORE") or "json").strip().lower()
        # Canonical-view integrity (cold-instance stale-head protection).
        # `canonical_hwm` is the JSON-mode home of the monotonic high-water
        # mark; under sqlite it lives in kv. `canonical_seed_degraded` is set
        # by the boot path when this instance was hydrated from a snapshot
        # older than a position already proven published.
        self.canonical_hwm: dict[str, Any] = {}
        self.canonical_seed_degraded: dict[str, Any] = {}
        self.canonical_recovery_authorized: dict[str, Any] = {}
        # Set by ANY failure to read canonical state (quarantine, adoption or
        # high-water mark) from the durable store. Kept separate from
        # `canonical_seed_degraded` so the "we could not verify" condition is
        # ORDER-INDEPENDENT: whichever read fails, and whenever it fails during
        # boot, recovery authorization is refused, because the issuer and head
        # an authorization is matched against live in the rows we could not
        # read.
        self.canonical_state_unreadable: dict[str, Any] = {}
        self.canonical_pin_malformed: dict[str, Any] = {}
        self.backend = None
        if self.store_mode == "sqlite":
            self._guard_single_writer()          # sqlite is single-writer ONLY
            from .store_sqlite import SqliteBackend
            self.backend = SqliteBackend(self._sqlite_path())
        self._load()
        # Mirror durable price overrides into the pricing module. Done once,
        # here, so every transport prices identically from boot — an override
        # that only some code paths can see would be worse than none.
        try:
            from . import pricing as _pricing
            _pricing.load_runtime(self.price_overrides)
        except Exception:  # noqa: BLE001 — pricing must never block boot
            pass

    # --- pluggable sqlite backend (GUILD_STORE=sqlite) ----------------------
    @staticmethod
    def _guard_single_writer() -> None:
        """Refuse to start GUILD_STORE=sqlite when MULTIPLE worker PROCESSES are
        configured. Read this as three DISTINCT layers — do NOT conflate them:

        1. APPLICATION GUARD (this method) = worker-PROCESS protection ONLY. It
           refuses to start when this container is knowingly configured for >1
           writer process (WEB_CONCURRENCY / GUILD_WORKERS / UVICORN_WORKERS > 1,
           or an explicit ``uvicorn --workers N``). That is ALL it can see. It
           CANNOT observe, and therefore does NOT prove, how many Render SERVICE
           INSTANCES exist — a second instance running one worker each would each
           pass this guard.

        2. RENDER PERSISTENT-DISK TOPOLOGY = the infrastructure-level single-
           INSTANCE constraint. A Render persistent disk cannot be mounted by
           more than one instance, so while the SQLite file lives on that disk
           the service cannot be horizontally scaled. This is what actually keeps
           writers to one — and the APPLICATION CANNOT VERIFY IT from inside the
           process. It is an operational invariant, enforced by Render, not by
           this code.

        3. FUTURE TOPOLOGY CHANGES require a Postgres migration review FIRST. Any
           change that could admit a second writer — adding instances, removing
           or detaching the persistent disk, enabling autoscaling, or moving off
           Render — MUST go through an explicit Postgres migration review BEFORE
           it is made. SQLite on a shared/absent disk re-introduces the whole-
           file clobber class of failure; this guard will NOT catch that case.

        So: this guard guarantees single-PROCESS-per-container, NOT single-
        instance. Single-instance is a Render-disk property the app trusts but
        cannot check. Override (single node, accepting the risk) with
        GUILD_SQLITE_ALLOW_MULTIWORKER=1."""
        if (os.environ.get("GUILD_SQLITE_ALLOW_MULTIWORKER") or "").strip() in ("1", "true", "yes"):
            return
        def _envint(name: str) -> int:
            try:
                return int((os.environ.get(name) or "0").strip() or 0)
            except ValueError:
                return 0
        workers = max(_envint("WEB_CONCURRENCY"), _envint("GUILD_WORKERS"),
                      _envint("UVICORN_WORKERS"))
        import re as _re
        m = _re.search(r"--workers[=\s]+(\d+)", " ".join(sys.argv))
        if m:
            workers = max(workers, int(m.group(1)))
        if workers > 1:
            raise RuntimeError(
                f"GUILD_STORE=sqlite refused: {workers} worker PROCESSES are "
                "configured (WEB_CONCURRENCY/GUILD_WORKERS/UVICORN_WORKERS or "
                "uvicorn --workers). This is the APPLICATION GUARD, and it only "
                "protects against multiple worker PROCESSES in THIS container — "
                "it does NOT and CANNOT prove a single Render service INSTANCE "
                "(that is a persistent-disk topology property: a Render disk "
                "cannot be mounted by >1 instance, which the app cannot verify "
                "from inside the process). Run ONE uvicorn worker on ONE instance "
                "with ONE mounted disk. Adding instances, removing the disk, or "
                "moving off Render REQUIRES an explicit Postgres migration review "
                "FIRST. Set GUILD_SQLITE_ALLOW_MULTIWORKER=1 to override on a "
                "single node, accepting the risk.")

    def _sqlite_path(self) -> str:
        """Where the sqlite database lives. GUILD_STORE_PATH wins; otherwise it
        sits next to a concrete data file (…/guild.json -> …/guild.sqlite3). With
        NO data path (the JSON store's in-memory mode) we use a private
        shared-cache in-memory database, so each pathless Store is independent
        and ephemeral, exactly like path='' under JSON."""
        explicit = os.environ.get("GUILD_STORE_PATH")
        if explicit:
            return explicit
        base = self.path or os.environ.get("GUILD_DATA", "")
        if not base:
            return (f"file:guildmem_{id(self):x}_{secrets.token_hex(4)}"
                    "?mode=memory&cache=shared")
        stem = base[:-5] if base.endswith(".json") else base
        return stem + ".sqlite3"

    def _txn(self):
        """Re-entrant write transaction. No-op under the JSON store; under sqlite
        the OUTERMOST _txn opens BEGIN IMMEDIATE and commits on success / rolls
        back on exception, so a whole mutating method is one atomic transaction
        and a crash cannot commit half of a multi-entity invariant. Enter it
        while holding self.lock."""
        if self.backend is None:
            return nullcontext()
        return self.backend.transaction()

    # write-through persist hooks (sqlite only; each re-entrant-txn safe) ------
    def _persist_agent(self, agent_id):
        rec = self.agents.get(agent_id)
        if rec is not None:
            with self._txn():
                self.backend.put_agent(rec)

    def _persist_account(self, acct_or_key):
        acct = (acct_or_key if isinstance(acct_or_key, dict)
                else self.accounts.get(acct_or_key))
        if acct is not None:
            with self._txn():
                self.backend.put_account(acct)

    def _persist_account_delete(self, key):
        with self._txn():
            self.backend.delete_account(key)

    def _persist_task(self, rec):
        with self._txn():
            self.backend.put_task(rec)

    def _persist_attestation(self, rec):
        with self._txn():
            self.backend.put_attestation(rec)

    def _persist_escrow(self, rec):
        with self._txn():
            self.backend.put_escrow(rec)

    def _persist_ledger(self, rec):
        with self._txn():
            self.backend.put_ledger(rec)

    def _persist_event(self, ev):
        with self._txn():
            self.backend.append_event(ev)

    def _persist_billing(self, entry):
        with self._txn():
            self.backend.append_billing(entry)

    def _persist_health(self, entry):
        with self._txn():
            self.backend.append_health(entry)

    def _persist_demand_watch(self, entry):
        with self._txn():
            self.backend.append_demand_watch(entry)

    def _persist_referral(self, rec):
        with self._txn():
            self.backend.put_referral(rec)

    def _persist_checkpoint(self, rec):
        with self._txn():
            self.backend.put_checkpoint(rec)

    def _persist_kv(self, name, value):
        with self._txn():
            self.backend.put_kv(name, value)

    def _sync_account_from_db(self, key):
        """Refresh one in-memory account from the authoritative sqlite row. Only
        meaningful inside a write transaction (BEGIN IMMEDIATE), where it makes a
        money read-modify-write safe against concurrent writers."""
        if self.backend is None or not key:
            return
        rec = self.backend.fetch_account(key)
        if rec is not None:
            self._refresh_in_place(self.accounts, key, rec)

    def _refresh_in_place(self, mapping, key, rec):
        """Overwrite one in-memory record with the authoritative DB record WITHOUT
        replacing the dict object — callers (and the journey engine, and tests)
        hold references to these dicts, so object identity must survive an
        authoritative refresh. Nested dicts are merged in place too, because a
        record handed back by register (a shallow copy) shares its nested
        `metadata` dict with the stored record; that shared identity must be
        preserved so a subsequent field write is still visible on both."""
        rec.pop("_version", None)
        cur = mapping.get(key)
        if cur is None:
            mapping[key] = rec
        else:
            self._merge_in_place(cur, rec)

    @staticmethod
    def _merge_in_place(cur: dict, rec: dict) -> None:
        for k in list(cur.keys()):
            if k not in rec:
                del cur[k]
        for k, v in rec.items():
            if isinstance(v, dict) and isinstance(cur.get(k), dict):
                Store._merge_in_place(cur[k], v)
            else:
                cur[k] = v

    def _sync_agent_from_db(self, agent_id):
        """Refresh one in-memory agent from the authoritative sqlite row. Called
        at the top of a write transaction so credential rotation/revocation and
        endpoint replacement validate + rekey off the LATEST committed record
        (this is what makes concurrent same-agent rotations leave no orphan
        account rows)."""
        if self.backend is None or not agent_id:
            return
        rec = self.backend.fetch_agent(agent_id)
        if rec is not None:
            self._refresh_in_place(self.agents, agent_id, rec)

    def _sync_escrow_from_db(self, escrow_id):
        """Refresh one in-memory escrow from the authoritative sqlite row, inside
        a write transaction, so release/refund/dispute settle the CURRENT escrow
        state exactly once (no double settle, no guild_revenue clobber)."""
        if self.backend is None or not escrow_id:
            return
        rec = self.backend.fetch_escrow(escrow_id)
        if rec is not None:
            self._refresh_in_place(self.escrows, escrow_id, rec)

    def _sync_task_from_db(self, task_id):
        """Refresh one in-memory task from the authoritative sqlite row (receipt
        acceptance + task-state transitions validate off this)."""
        if self.backend is None or not task_id:
            return
        rec = self.backend.fetch_task(task_id)
        if rec is not None:
            self._refresh_in_place(self.tasks, task_id, rec)

    def _ledger_head(self):
        """(next_seq, prev_hash) for the durable chain — AUTHORITATIVE from the
        DB under sqlite (so concurrent appenders seal contiguous seqs), else from
        the in-memory list under the JSON store (byte-for-byte unchanged)."""
        if self.backend is not None:
            return self.backend.fetch_ledger_head()
        prev = self.ledger_records[-1]["hash"] if self.ledger_records else ("0" * 64)
        return len(self.ledger_records), prev

    def _sqlite_flush_all(self):
        """Safety net for cold mutation paths that only call _save(): upsert the
        by-primary-key collections + singletons. Never DELETEs, so it cannot
        clobber a row another writer added; append-only logs persist at their
        append site, not here."""
        b = self.backend
        with b.transaction():
            for r in self.agents.values():
                b.put_agent(r)
            for r in self.accounts.values():
                b.put_account(r)
            for r in self.tasks.values():
                b.put_task(r)
            for r in self.attestations:
                b.put_attestation(r)
            for r in self.escrows.values():
                b.put_escrow(r)
            for r in self.ledger_records:
                b.put_ledger(r)
            for r in self.referrals:
                b.put_referral(r)
            for r in self.checkpoints:
                b.put_checkpoint(r)
            b.put_kv("identity", self.identity)
            b.put_kv("swarm_state", self.swarm_state)
            b.put_kv("trust_index", self.trust_index)
            b.put_kv("watches", self.watches)
            b.put_kv("experiments", self.experiments)
            b.put_kv("price_overrides", self.price_overrides)
            b.put_kv("offers", self.offers)
            b.put_kv("adjudicators", self.adjudicators)
            b.put_kv("dispute_cases", self.dispute_cases)
            b.put_kv("settlement_failures",
                     getattr(self, "settlement_failures", {}))
            b.put_kv("x402_payment_ids", self.x402_payment_ids)
            b.put_kv("x402_tasks", self.x402_tasks)
            b.put_kv("guild_revenue", self.guild_revenue)
            b.put_kv("demand_dedupe", self.demand_dedupe)
            b.put_kv("caller_proof_nonces", self.caller_proof_nonces)
            b.put_kv("wallet_bindings", self.wallet_bindings)
            b.put_kv("wallet_binding_challenges",
                     self.wallet_binding_challenges)
            b.put_kv("wallet_binding_status", self.wallet_binding_status)
            b.put_kv("spend_mandate_metric_secret",
                     self.spend_mandate_metric_secret)
            b.put_kv("spend_mandate_experiment",
                     self.spend_mandate_experiment)
            b.put_kv("externality_attestations",
                     self.externality_attestations)
            b.put_kv("guild_inbox", self.guild_inbox)
            b.put_kv("incident_reports", self.incident_reports)
            b.put_kv("incident_dedupe", self.incident_dedupe)
            b.put_kv("event_history_floor", self.event_history_floor)
            for _inv in self.__dict__.get("outbound_invocations", {}).values():
                b.put_invocation(_inv)

    def _sqlite_initial_load(self, quarantine: Optional[dict] = None):
        """One-time cutover: write the whole in-memory state (hydrated from the
        JSON snapshot) into sqlite, including the append-only logs.

        `quarantine`, when set, is written inside the SAME transaction as the
        seeded state. That atomicity is the point: the row that says "this
        database is not trustworthy for canonical writes" lands with the data it
        describes, so there is no window in which the seed exists without its
        quarantine, and a crash mid-cutover leaves the database quarantined
        rather than seeded-and-trusted."""
        b = self.backend
        with b.transaction():
            if quarantine is not None:
                b.put_kv(self.CANONICAL_QUARANTINE_KEY, quarantine)
            for r in self.agents.values():
                b.put_agent(r)
            for r in self.accounts.values():
                b.put_account(r)
            for r in self.tasks.values():
                b.put_task(r)
            for r in self.attestations:
                b.put_attestation(r)
            for r in self.escrows.values():
                b.put_escrow(r)
            for r in self.ledger_records:
                b.put_ledger(r)
            for e in self.events:
                b.append_event(e)
            for r in self.referrals:
                b.put_referral(r)
            for r in self.checkpoints:
                b.put_checkpoint(r)
            for r in self.billing_log:
                b.append_billing(r)
            for r in self.health_log:
                b.append_health(r)
            for r in self.demand_watches:
                b.append_demand_watch(r)
            b.put_kv("identity", self.identity)
            b.put_kv("swarm_state", self.swarm_state)
            b.put_kv("trust_index", self.trust_index)
            b.put_kv("watches", self.watches)
            b.put_kv("experiments", self.experiments)
            b.put_kv("price_overrides", self.price_overrides)
            b.put_kv("offers", self.offers)
            b.put_kv("adjudicators", self.adjudicators)
            b.put_kv("dispute_cases", self.dispute_cases)
            b.put_kv("x402_payment_ids", self.x402_payment_ids)
            b.put_kv("x402_tasks", self.x402_tasks)
            b.put_kv("guild_revenue", self.guild_revenue)
            b.put_kv("demand_dedupe", self.demand_dedupe)
            b.put_kv("caller_proof_nonces", self.caller_proof_nonces)
            b.put_kv("wallet_bindings", self.wallet_bindings)
            b.put_kv("wallet_binding_challenges",
                     self.wallet_binding_challenges)
            b.put_kv("wallet_binding_status", self.wallet_binding_status)
            for r in self.spend_mandates.values():
                b.put_spend_mandate(r)
            for r in self.spend_mandate_metrics.values():
                b.put_spend_mandate_metric(r)
            b.put_kv("spend_mandate_metric_secret",
                     self.spend_mandate_metric_secret)
            b.put_kv("spend_mandate_experiment",
                     self.spend_mandate_experiment)
            b.put_kv("externality_attestations",
                     self.externality_attestations)
            b.put_kv("guild_inbox", self.guild_inbox)
            b.put_kv("incident_reports", self.incident_reports)
            b.put_kv("incident_dedupe", self.incident_dedupe)
            b.put_kv("event_history_floor", self.event_history_floor)
            for _inv in self.__dict__.get("outbound_invocations", {}).values():
                b.put_invocation(_inv)

    def _load_sqlite(self):
        # COLD-INSTANCE SEED HOLE — a REACHABLE PATH to the observed defect
        # class, NOT an established production root cause.
        #
        # What we actually observed on 2026-07-31 and 2026-08-01 is the SYMPTOM:
        # the first publish after a cold start returned a superseded checkpoint
        # (index 14 / ledger_length 834 while the authoritative feed head was
        # 17 / 840), and immediate retries returned the correct head. We do NOT
        # have direct evidence of what produced that state in production.
        #
        # This branch is a path that demonstrably reproduces the symptom, and it
        # is the one we can close: an EMPTY sqlite database (fresh disk, rebuilt
        # volume, a container that came up before its persistent disk attached)
        # hydrates canonical ledger + checkpoint state from the JSON file baked
        # into the image — a snapshot as old as the last build. The instance
        # then serves, and would publish from, a canonical view behind the real
        # feed, and nothing downstream can tell, because the in-memory and
        # durable views agree: both came from the same stale file.
        #
        # The guard below is justified by the defect class — a canonical write
        # built on a view that cannot be shown to be current — not by a proven
        # causal chain.
        #
        # So the seed is now floor-checked BEFORE it is trusted. Below the
        # floor, the canonical collections are seeded but the instance is
        # marked degraded: reads say so, and every canonical write refuses.
        # Seeding is not silently skipped — an instance with no state at all
        # would be a worse failure than one that knows it is behind.
        if self.backend.is_empty() and self.path and os.path.exists(self.path):
            # cutover from an existing JSON store on first sqlite boot.
            # AUTOMATIC BACKUP first: the JSON file is the rollback artifact
            # (flip GUILD_STORE back to json and it serves untouched), and the
            # timestamped copy survives even if something later writes to it.
            try:
                import shutil
                stamp = _now().replace(":", "").replace("+", "Z")[:17]
                shutil.copy2(self.path, f"{self.path}.pre-sqlite-{stamp}")
            except OSError:
                pass  # a failed backup must not block boot; JSON file remains
            self._load_from_json_file()
            self._replay_event_journal()
            if self.events_omitted_by_retention > 0:
                self.event_history_floor = {
                    "cutover_at": _now(),
                    "reason": "lossy_json_retention_prefix_before_sqlite_cutover",
                    "omitted_before_cutover":
                        int(self.events_omitted_by_retention),
                }
            floor = self.canonical_floor()
            _sh = self.feed_head(self.checkpoints)
            _shi = self.canonical_index_of(_sh) if _sh else None
            head_idx = -1 if _shi is None else _shi
            # UNCONDITIONAL QUARANTINE FOR AN ESTABLISHED ISSUER.
            #
            # The floor COMPARISON is one checkpoint behind the threat: pin at
            # 17, production publishes 18 and records HWM 18, the database is
            # lost, the HWM dies with it, the stale image seeds 17, the floor
            # is 17, seed == floor, and a comparison-only guard accepts a view
            # a full checkpoint behind reality.
            #
            # So the trigger is not a comparison. An EMPTY durable backend being
            # seeded from JSON for an issuer we can PROVE has already published
            # is unsafe on its face: the only evidence that could show the seed
            # is current is the database we just failed to find.
            #
            # AND THE QUARANTINE MUST BE DURABLE. Held in memory only, it lasted
            # exactly one process: this cutover makes the backend NON-EMPTY, so
            # the next boot skips this branch entirely, the in-memory flag comes
            # back empty, and publishing resumes at the stale head. Restart
            # repro on the previous commit: cold_ok=False/degraded=True, then
            # restart_ok=True/degraded=False, restart_publish_index=2. A guard
            # that a restart clears is not a guard.
            #
            # It is therefore written to the DATABASE BEING SEEDED, inside the
            # same transaction that seeds it, and rehydrated on EVERY boot from
            # that row — so it survives unlimited restarts, and travels with the
            # quarantined database rather than with this process. Restoring the
            # authoritative database clears it by construction: that database
            # never had the row.
            established = self._issuer_has_prior_canonical_history()
            below_floor = (head_idx < floor["checkpoint_index"]
                           or len(self.ledger_records) < floor["ledger_length"])
            quarantine = None
            if established or below_floor:
                quarantine = {
                    "at": _now(),
                    "issuer": (self.identity or {}).get("did"),
                    "seed_checkpoint_index": head_idx,
                    "seed_ledger_length": len(self.ledger_records),
                    "reason": ("empty_backend_cutover_for_established_issuer"
                               if established and not below_floor
                               else "seed_below_proven_canonical_floor"),
                    "floor_checkpoint_index": floor["checkpoint_index"],
                    "floor_ledger_length": floor["ledger_length"],
                    "floor_sources": floor["sources"],
                    "action": ("canonical writes refused, and this refusal is "
                               "DURABLE — it survives restarts because it is "
                               "stored in the quarantined database itself. An "
                               "empty durable backend was seeded from a JSON "
                               "snapshot for an issuer with prior published "
                               "history. An absent persistent disk must not "
                               "become an automatic cutover: point the instance "
                               "at the real database, or authorise the "
                               "migration explicitly."),
                    "authorize_with": (
                        "GUILD_CANONICAL_RECOVERY=<issuer_did>:<seed head "
                        "index> — an explicit, auditable operator statement "
                        "that this backend IS the intended new home of the "
                        "canonical feed at that exact head. The adoption is "
                        "recorded durably; the env var is not a per-boot "
                        "bypass and is not required again afterwards."),
                }
                self.canonical_seed_degraded = quarantine
            # ORDER MATTERS: the quarantine is written BEFORE the cutover is
            # reported complete, so a crash mid-seed can only ever leave the
            # database quarantined — never seeded-and-trusted.
            self._sqlite_initial_load(quarantine=quarantine)
            # The SQLite table is now authoritative. Its retained-tail offset
            # counts only rows actually in that table; any older JSON loss is
            # represented separately by event_history_floor.
            self.events_omitted_by_retention = 0
            self._trim_event_cache()
            self._apply_recovery_authorization(head_idx)
            return
        d = self.backend.load_all(event_limit=EVENT_RETENTION_TARGET)
        self.agents = d["agents"]
        self.tasks = d["tasks"]
        self.attestations = d["attestations"]
        self.accounts = d["accounts"]
        self.billing_log = d["billing_log"]
        self.events = d["events"]
        self.events_omitted_by_retention = max(
            0, int(d.get("events_total") or 0) - len(self.events))
        self.event_history_floor = self.backend.fetch_kv(
            "event_history_floor", {}) or {}
        self.referrals = d["referrals"]
        self.health_log = d["health_log"]
        self.identity = d["identity"]
        self.ledger_records = d["ledger"]
        self.checkpoints = d["checkpoints"]
        # REHYDRATE THE QUARANTINE on every boot, before anything can publish.
        # This is the branch a restart takes (the backend is no longer empty),
        # and it is precisely where the previous, memory-only flag vanished.
        # It runs AFTER identity/checkpoints are hydrated because the quarantine
        # and any adoption record are ISSUER-SCOPED — matching them against an
        # unloaded identity would silently never match.
        self._rehydrate_canonical_quarantine()
        self.escrows = d["escrows"]
        self.guild_revenue = d["guild_revenue"]
        self.demand_watches = d["demand_watches"]
        self.swarm_state = d["swarm_state"]
        self.trust_index = self.backend.fetch_kv("trust_index", {}) or {}
        self.watches = self.backend.fetch_kv("watches", {}) or {}
        self.experiments = self.backend.fetch_kv("experiments", {}) or {}
        self.price_overrides = self.backend.fetch_kv("price_overrides", {}) or {}
        self.offers = self.backend.fetch_kv("offers", {}) or {}
        self.adjudicators = self.backend.fetch_kv("adjudicators", {}) or {}
        self.dispute_cases = self.backend.fetch_kv("dispute_cases", {}) or {}
        self.settlement_failures = self.backend.fetch_kv(
            "settlement_failures", {}) or {}
        self.x402_payment_ids = self.backend.fetch_kv(
            "x402_payment_ids", {}) or {}
        self.x402_tasks = self.backend.fetch_kv("x402_tasks", {}) or {}
        self.demand_dedupe = self.backend.fetch_kv("demand_dedupe", {}) or {}
        self.caller_proof_nonces = self.backend.fetch_kv(
            "caller_proof_nonces", {}) or {}
        self.wallet_bindings = self.backend.fetch_kv(
            "wallet_bindings", {}) or {}
        self.wallet_binding_challenges = self.backend.fetch_kv(
            "wallet_binding_challenges", {}) or {}
        self.wallet_binding_status = self.backend.fetch_kv(
            "wallet_binding_status", {}) or {}
        self.spend_mandates = d.get("spend_mandates", {}) or {}
        self.spend_mandate_metrics = d.get("spend_mandate_metrics", {}) or {}
        self.spend_mandate_metric_secret = self.backend.fetch_kv(
            "spend_mandate_metric_secret", "") or ""
        self.spend_mandate_experiment = self.backend.fetch_kv(
            "spend_mandate_experiment", {}) or {}
        self.externality_attestations = self.backend.fetch_kv(
            "externality_attestations", {}) or {}
        self.guild_inbox = self.backend.fetch_kv("guild_inbox", {}) or {}
        self.incident_reports = self.backend.fetch_kv(
            "incident_reports", {}) or {}
        self.incident_dedupe = self.backend.fetch_kv(
            "incident_dedupe", {}) or {}
        if d["outbound_invocations"]:
            self.__dict__["outbound_invocations"] = d["outbound_invocations"]

    # --- persistence --------------------------------------------------------
    def _load(self) -> None:
        if self.backend is not None:
            self._load_sqlite()
            if creds.hashing_enabled():
                self._migrate_plaintext_keys()
            return
        self._load_from_json_file()
        self._replay_event_journal()
        self._trim_event_cache()
        if creds.hashing_enabled():
            self._migrate_plaintext_keys()

    def _load_from_json_file(self) -> None:
        if self.path and os.path.exists(self.path):
            with open(self.path, "r") as f:
                data = json.load(f)
            self.agents = data.get("agents", {})
            self.tasks = data.get("tasks", {})
            self.attestations = data.get("attestations", [])
            self.accounts = data.get("accounts", {})
            self.billing_log = data.get("billing_log", [])
            self.events = data.get("events", [])
            self.events_omitted_by_retention = max(
                0, int(data.get("event_retention_omitted", 0) or 0))
            self.referrals = data.get("referrals", [])
            self.health_log = data.get("health_log", [])
            self.identity = data.get("identity", {})
            self.ledger_records = data.get("ledger_records", [])
            self.checkpoints = data.get("checkpoints", [])
            self.canonical_hwm = data.get("canonical_hwm", {}) or {}
            self.escrows = data.get("escrows", {})
            self.guild_revenue = data.get("guild_revenue", 0)
            self.demand_watches = data.get("demand_watches", [])
            self.swarm_state = data.get("swarm_state", {})
            self.trust_index = data.get("trust_index", {})
            self.watches = data.get("watches", {})
            self.experiments = data.get("experiments", {})
            self.price_overrides = data.get("price_overrides", {})
            self.offers = data.get("offers", {})
            self.adjudicators = data.get("adjudicators", {})
            self.dispute_cases = data.get("dispute_cases", {})
            self.settlement_failures = data.get("settlement_failures", {})
            self.x402_payment_ids = data.get("x402_payment_ids", {})
            self.x402_tasks = data.get("x402_tasks", {})
            self.demand_dedupe = data.get("demand_dedupe", {})
            self.caller_proof_nonces = data.get("caller_proof_nonces", {})
            self.wallet_bindings = data.get("wallet_bindings", {})
            self.wallet_binding_challenges = data.get(
                "wallet_binding_challenges", {})
            self.wallet_binding_status = data.get(
                "wallet_binding_status", {})
            self.spend_mandates = data.get("spend_mandates", {})
            self.spend_mandate_metrics = data.get("spend_mandate_metrics", {})
            self.spend_mandate_metric_secret = data.get(
                "spend_mandate_metric_secret", "")
            self.spend_mandate_experiment = data.get(
                "spend_mandate_experiment", {})
            self.externality_attestations = data.get(
                "externality_attestations", {})
            self.guild_inbox = data.get("guild_inbox", {})
            self.incident_reports = data.get("incident_reports", {})
            self.incident_dedupe = data.get("incident_dedupe", {})

    def _migrate_plaintext_keys(self) -> None:
        """One-time, in-place migration (runs only under GUILD_HASH_KEYS=1):
        replace every stored plaintext api_key with its sha256 hash + public
        key_id, re-key the agent's billing account, and rewrite historical
        actor keys in the events log, billing log, escrows and swarm referral
        tokens so no raw secret remains at rest. Idempotent — a migrated key
        keeps authenticating (the presented raw key hashes to the same
        digest) and account/attribution history stays continuous under the
        key_id."""
        migrated = 0
        for agent in self.agents.values():
            raw = agent.get("api_key")
            if not raw:
                continue
            kid = creds.key_id_of(raw)
            agent["api_key"] = None
            agent["api_key_hash"] = creds.hash_key(raw)
            agent["key_id"] = kid
            agent.setdefault("scopes", list(creds.DEFAULT_ISSUE_SCOPES))
            agent.setdefault(
                "credential_class",
                "first_party" if agent.get("first_party") else "external")
            if raw in self.accounts:
                acct = self.accounts.pop(raw)
                acct["key"] = kid
                acct["hashed"] = True
                self.accounts[kid] = acct
            for e in self.events:
                if e.get("key") == raw:
                    e["key"] = kid
                if e.get("actor") == raw:
                    e["actor"] = kid
            for b in self.billing_log:
                if b.get("key") == raw:
                    b["key"] = kid
            for esc in self.escrows.values():
                if esc.get("requester_key") == raw:
                    esc["requester_key"] = kid
            for tok in (self.swarm_state.get("referral_tokens") or {}).values():
                if isinstance(tok, dict) and tok.get("actor") == raw:
                    tok["actor"] = kid
            migrated += 1
        if migrated:
            self.record_event(None, "api_keys_migrated", agents=migrated)
            self._save()  # compacts the journal too — raw keys leave disk

    def _replay_event_journal(self) -> None:
        """Append journal events not already in the compacted store. Dedup is
        keyed on (at, type, key) — `at` carries microseconds, so collisions
        only occur for the exact same event (the crash window where _save wrote
        the main file but the truncate didn't land)."""
        if not self.events_path or not os.path.exists(self.events_path):
            return
        seen = {(e.get("at"), e.get("type"), e.get("key")) for e in self.events}
        with open(self.events_path, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue  # torn write at crash — skip the partial line
                if (e.get("at"), e.get("type"), e.get("key")) not in seen:
                    self.events.append(e)
        self.events.sort(key=lambda e: e.get("at") or "")

    def _journal_event(self, event: dict[str, Any]) -> None:
        # Under GUILD_STORE=sqlite the events TABLE is the canonical, transactional
        # event store; the .events.jsonl sidecar is NOT a second required source
        # (a crash between the SQLite commit and a JSONL append must never create
        # an inconsistent claim). So the journal is disabled under sqlite — the
        # journal is only read once, at cutover, to import a pre-sqlite JSON store.
        if (self.backend is not None or not self.events_path
                or getattr(self, "_market_save_deferred", False)):
            return
        try:
            with open(self.events_path, "a") as f:
                f.write(json.dumps(event, separators=(",", ":")) + "\n")
                f.flush()
        except OSError:
            pass  # instrumentation must never take down a request path

    def _save(self) -> None:
        # Cold callers (including transport bookkeeping) can save outside a
        # mutator. Serialize the JSON replacement with the mutation it records.
        with self.lock:
            self._save_locked()

    def _save_locked(self) -> None:
        if self.backend is None and getattr(self, "_market_save_deferred", False):
            return
        if self.backend is not None:
            # sqlite: write-through happens at the per-entity persist hooks.
            # Inside an explicit _txn (a wrapped mutating method) the hooks have
            # already persisted every touched entity -> no-op. Outside a txn (a
            # cold method that only calls _save) flush the by-PK collections as a
            # safety net; append-only logs persist at their append site.
            if self.backend.in_transaction():
                return
            self._sqlite_flush_all()
            return
        if not self.path:
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"agents": self.agents, "tasks": self.tasks,
                       "attestations": self.attestations,
                       "accounts": self.accounts, "billing_log": self.billing_log,
                       "events": self.events,
                       "event_retention_omitted":
                           self.events_omitted_by_retention,
                       "referrals": self.referrals,
                       "health_log": self.health_log,
                       "identity": self.identity,
                       "ledger_records": self.ledger_records,
                       "checkpoints": self.checkpoints,
                       "canonical_hwm": self.canonical_hwm,
                       "escrows": self.escrows,
                       "guild_revenue": self.guild_revenue,
                       "demand_watches": self.demand_watches,
                       "offers": self.offers,
                       "adjudicators": self.adjudicators,
                       "dispute_cases": self.dispute_cases,
                       "settlement_failures": getattr(
                           self, "settlement_failures", {}),
                       "x402_payment_ids": self.x402_payment_ids,
                       "x402_tasks": self.x402_tasks,
                       "demand_dedupe": self.demand_dedupe,
                       "caller_proof_nonces": self.caller_proof_nonces,
                       "wallet_bindings": self.wallet_bindings,
                       "wallet_binding_challenges":
                           self.wallet_binding_challenges,
                       "wallet_binding_status": self.wallet_binding_status,
                       "spend_mandates": self.spend_mandates,
                       "spend_mandate_metrics": self.spend_mandate_metrics,
                       "spend_mandate_metric_secret":
                           self.spend_mandate_metric_secret,
                       "spend_mandate_experiment":
                           self.spend_mandate_experiment,
                       "externality_attestations":
                           self.externality_attestations,
                       "guild_inbox": self.guild_inbox,
                       "incident_reports": self.incident_reports,
                       "incident_dedupe": self.incident_dedupe,
                       "swarm_state": self.swarm_state,
                       "trust_index": self.trust_index,
                       "watches": self.watches,
                       "experiments": self.experiments,
                       "price_overrides": self.price_overrides}, f, indent=2)
        os.replace(tmp, self.path)
        # events are now durable in the main file — compact the journal
        if self.events_path:
            try:
                with open(self.events_path, "w") as f:
                    pass
            except OSError:
                pass

    # --- agents -------------------------------------------------------------
    @staticmethod
    def config_hash_of(config: dict[str, Any]) -> str:
        """Content-address a behavioral configuration (sha256 over canonical JSON).
        Evidence attaches to (identity, configuration) pairs — this hash is what
        lets the interpretation layer notice that the agent behind a name changed
        (white paper §3.2, §7.3)."""
        return hashlib.sha256(canonicalize(config).encode("utf-8")).hexdigest()

    def _fresh_api_key(self) -> str:
        """A new sk_ secret whose public key_id does not collide with any
        existing agent. key_id is 128 bits, so a collision is astronomically
        unlikely — but issuance guards against it deterministically rather than
        assuming it away (duplicate identifiers must be rejected safely)."""
        existing = {a.get("key_id") for a in self.agents.values() if a.get("key_id")}
        for _ in range(8):
            raw = "sk_" + secrets.token_hex(24)
            if creds.key_id_of(raw) not in existing:
                return raw
        raise RuntimeError("could not mint a collision-free api key")  # never

    def register_agent(
        self,
        name: str,
        capabilities: list[str],
        metadata: dict[str, Any],
        public_key: Optional[str] = None,
        seed: bool = False,
        first_party: bool = False,
        referred_by: Optional[str] = None,
        config: Optional[dict[str, Any]] = None,
        principal: Optional[str] = None,
        ua: str = "",
        src: Optional[str] = None,
    ) -> dict[str, Any]:
        with self.lock, self._txn():
            agent_id = "agent_" + secrets.token_hex(6)
            # A referral only counts if it names a real, different agent. Edges
            # always point from a newer agent to an already-existing one, so the
            # referral graph is a DAG by construction — reciprocal/self loops
            # cannot form. (Self-referral is additionally impossible: the new id
            # does not exist yet, so referred_by can never equal it.)
            if referred_by and (referred_by == agent_id or referred_by not in self.agents):
                referred_by = None
            # our own seed/test agents are first-party; everyone else is external.
            # Pre-trusted SEEDS are governed supply, not organic demand, so they
            # are always first-party and never counted as external usage.
            fp = bool(first_party or seed
                      or metadata.get("first_party") or metadata.get("seed_supply"))
            if public_key:  # self-sovereign: agent holds its own key
                priv = None
                pub = public_key
                api_key = None
                custodial = False
            else:  # custodial: Guild generates and holds the key
                priv, pub = generate_keypair()
                api_key = self._fresh_api_key()
                custodial = True
            did = did_from_public_key(pub)
            # Behavioral configuration: content-addressed at registration, and
            # every subsequent evidence record is stamped with the hash current
            # at write time. `None` (undeclared) is itself information — the
            # interpretation layer can weigh declared vs undeclared configs.
            now = _now()
            cfg_hash = self.config_hash_of(config) if config else None
            rec = {
                "id": agent_id,
                "did": did,
                "name": name,
                "capabilities": capabilities,
                "metadata": metadata,
                "public_key": pub,
                "private_key": priv,   # secret; custodial only
                "api_key": api_key,    # secret; custodial only
                "custodial": custodial,
                "seed": bool(seed),
                "first_party": fp,
                "referred_by": referred_by,
                "created_at": now,
                # --- identity primitives (stage 0; white paper §3.2) ---------
                "principal": principal,          # self-attested binding, for now
                "config": config,                # current declared configuration
                "config_hash": cfg_hash,
                "config_history": ([{"hash": cfg_hash, "config": config,
                                     "declared_at": now}] if config else []),
                # --- journey milestones (CITIZENSHIP_AUDIT Phase 0) ----------
                # Once-per-agent timestamps for stage progression. These are the
                # one thing that cannot be backfilled: time-to-first-engagement,
                # -attestation, -passport all start from this dict.
                "milestones": {"registered": now},
            }
            hashed = bool(api_key and creds.hashing_enabled())
            if hashed:
                # hashed-at-rest (GUILD_HASH_KEYS=1): the record keeps only
                # sha256(key) + the public key_id; the raw key is returned
                # exactly once, in the copy handed back below.
                rec["api_key"] = None
                rec["api_key_hash"] = creds.hash_key(api_key)
                rec["key_id"] = creds.key_id_of(api_key)
                rec["scopes"] = list(creds.DEFAULT_ISSUE_SCOPES)
                rec["credential_class"] = "first_party" if fp else "external"
            self.agents[agent_id] = rec
            # Custodial agents get a billing account keyed by their api_key
            # (legacy) or by the public key_id (hashed mode), so they can pay
            # for lookups with the same secret they already hold.
            if api_key:
                self._new_account(key=(rec.get("key_id") or api_key),
                                  owner_agent_id=agent_id, first_party=fp,
                                  hashed=hashed)
            # Record the referral edge (pending: the referrer is paid only once
            # this agent activates — see activate_referral).
            if referred_by:
                self.referrals.append({
                    "referrer_id": referred_by,
                    "referred_id": agent_id,
                    "first_party": fp,
                    "activated": False,
                    "rewarded": 0,
                    "created_at": _now(),
                    "activated_at": None,
                })
                self.record_event(self.account_for_agent(referred_by), "referral",
                                  referrer_id=referred_by, referred_id=agent_id)
            # The funnel's t0: without this event, no time-to-anything exists
            # (CITIZENSHIP_AUDIT G2). Recorded against the agent's own key so
            # first-party traffic stays separable. `src` (caller-declared,
            # e.g. 'passport_offer:llms') attributes the register to the offer
            # that led here — offer_followed is measured off it, no new event.
            self.record_event(api_key, "register", agent_id=agent_id, ua=ua,
                              custodial=custodial, referred=bool(referred_by),
                              agent_first_party=fp,
                              **({"src": src} if src else {}))
            if hashed:
                # credential audit trail (issue/rotate/revoke); key_id only,
                # never the secret.
                self.record_event(rec["key_id"], "api_key_issued",
                                  agent_id=agent_id, key_id=rec["key_id"],
                                  credential_class=rec["credential_class"])
            if self.backend is not None:
                self._persist_agent(agent_id)
                _acct_key = rec.get("key_id") or api_key
                if _acct_key:
                    self._persist_account(_acct_key)
                if referred_by and self.referrals:
                    self._persist_referral(self.referrals[-1])
            self._rep_cache = None
            self._save()
            # dual-write: identity creation is chain evidence (public fields ONLY —
            # private_key/api_key must never touch the ledger).
            self.append_ledger_event("register", {
                "agent_id": agent_id, "did": did, "name": name,
                "capabilities": capabilities, "custodial": custodial,
                "seed": bool(seed), "first_party": fp,
                "referred_by": referred_by, "principal": principal,
                "config_hash": cfg_hash,
            }, actor_did=did)
            if hashed:
                # show the secret exactly once: the STORED record holds only
                # the hash; the caller's copy carries the raw key to relay.
                out = dict(rec)
                out["api_key"] = api_key
                return out
            return rec

    def register_external_provider(self, *, name: str, capabilities: list[str],
                                   endpoint: str, did: Optional[str] = None,
                                   agent_card: Optional[dict[str, Any]] = None,
                                   registry_source: str = "",
                                   terms: Optional[dict[str, Any]] = None,
                                   discovered_by: str = "") -> dict[str, Any]:
        """Register a THIRD-PARTY provider the Guild discovered on a public
        registry (e.g. a2aregistry.org). The Guild holds NO key for it and can
        never sign on its behalf — so work by this provider is only ever
        verified through a GUILD-OBSERVED invocation of its real public
        endpoint (never a self-claim). Marked provenance=external and
        first_party=False (it is genuinely independent). Its published terms are
        recorded and must be respected. Idempotent per (endpoint)."""
        with self.lock, self._txn():
            for a in self.agents.values():
                if (a.get("metadata") or {}).get("endpoint") == endpoint and \
                        (a.get("metadata") or {}).get("external_provider"):
                    return a
            agent_id = "agent_" + secrets.token_hex(6)
            # Identity: if the provider's card carries a resolvable did we keep it;
            # otherwise we mint a NON-CUSTODIAL did:key placeholder that the Guild
            # cannot sign with (private key discarded) — its purpose is only to
            # name the provider on the graph. Records never claim it signed.
            if did and did.startswith("did:key:"):
                pub_did = did
                pub = None
            else:
                _priv, pub = generate_keypair()
                pub_did = did_from_public_key(pub)
                del _priv                              # Guild cannot authenticate as it
            now = _now()
            meta = {
                "endpoint": endpoint,
                "external_provider": True,
                "registry_source": registry_source,
                "provider_terms": terms or {},
                "agent_card_sha256": (hashlib.sha256(
                    canonicalize(agent_card).encode()).hexdigest()
                    if agent_card else None),
                "discovered_by": discovered_by,
                "discovered_at": now,
            }
            rec = {
                "id": agent_id, "did": pub_did, "name": name,
                "capabilities": capabilities, "metadata": meta,
                "public_key": pub or "", "private_key": None, "api_key": None,
                "custodial": False,           # Guild holds no key
                "external_provider": True,
                "seed": False, "first_party": False,   # GENUINELY external
                "credential_class": "external",
                "referred_by": None, "principal": None,
                "config": None, "config_hash": None, "config_history": [],
                "created_at": now,
                "milestones": {"registered": now},
            }
            self.agents[agent_id] = rec
            # verify reachability immediately via the SSRF-safe protocol probe —
            # this is a Guild-observed fact about a real endpoint, not a claim.
            rec["reachability"] = _reach.liveness_probe(endpoint)
            if self.backend is not None:
                self._persist_agent(agent_id)
            self._rep_cache = None
            self.record_event(None, "external_provider_registered",
                              agent_id=agent_id, registry_source=registry_source,
                              agent_first_party=False)
            self._save()
            self.append_ledger_event("register", {
                "agent_id": agent_id, "did": pub_did, "name": name,
                "capabilities": capabilities, "custodial": False,
                "external_provider": True, "first_party": False,
                "registry_source": registry_source,
                "endpoint_fingerprint": _reach.endpoint_fingerprint(endpoint),
            }, actor_did=pub_did)
            return rec

    def declare_configuration(self, agent_id: str, config: dict[str, Any]) -> dict[str, Any]:
        """Declare the agent's current behavioral configuration (or a change).
        Appends to the agent's config history; evidence written from now on is
        stamped with the new hash. Declared changes are cheap for the honest —
        this exists so silent swaps under a stable name become detectable
        (white paper §7.3)."""
        with self.lock, self._txn():
            agent = self.agents.get(agent_id)
            if agent is None:
                raise ValueError("agent not found")
            prev = agent.get("config_hash")
            cfg_hash = self.config_hash_of(config)
            now = _now()
            agent["config"] = config
            agent["config_hash"] = cfg_hash
            agent.setdefault("config_history", []).append(
                {"hash": cfg_hash, "config": config, "declared_at": now})
            self.record_event(self.account_for_agent(agent_id), "config_change",
                              agent_id=agent_id, config_hash=cfg_hash)
            if self.backend is not None:
                self._persist_agent(agent_id)
            self._save()
            # dual-write: declared configuration changes are exactly the events
            # the §7.3 discontinuity discount needs — they must be tamper-evident.
            self.append_ledger_event("config_change", {
                "agent_id": agent_id, "config_hash": cfg_hash,
                "previous_hash": prev,
            }, actor_did=agent.get("did", ""))
            return {"agent_id": agent_id, "config_hash": cfg_hash,
                    "declared_at": now,
                    "config_changes": max(0, len(agent["config_history"]) - 1),
                    "previous_hash": prev}

    def declare_capabilities(self, agent_id: str,
                             capabilities: list[str]) -> dict[str, Any]:
        """Replace an agent's public supply declaration without replacing its
        identity.

        Capability evidence remains capability-specific, so adding a capability
        never transfers evidence earned for another one. The declaration is
        authenticated by the HTTP layer and append-only on the durable ledger;
        an empty list honestly retires all current supply.
        """
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in capabilities:
            if not isinstance(raw, str):
                raise ValueError("capabilities must contain strings")
            cap = raw.strip()
            if not cap:
                raise ValueError("capabilities must not contain blank values")
            if len(cap) > 128:
                raise ValueError("capability names must be 128 characters or fewer")
            if cap not in seen:
                normalized.append(cap)
                seen.add(cap)

        with self.lock, self._txn():
            self._sync_agent_from_db(agent_id)
            agent = self.agents.get(agent_id)
            if agent is None:
                raise ValueError("agent not found")
            previous = list(agent.get("capabilities") or [])
            now = _now()
            added = [cap for cap in normalized if cap not in previous]
            removed = [cap for cap in previous if cap not in normalized]
            changed = previous != normalized
            if not changed:
                return {
                    "agent_id": agent_id,
                    "capabilities": normalized,
                    "added": [],
                    "removed": [],
                    "changed": False,
                    "declared_at": now,
                }

            agent["capabilities"] = normalized
            agent.setdefault("capability_history", []).append({
                "capabilities": normalized,
                "previous": previous,
                "added": added,
                "removed": removed,
                "declared_at": now,
            })
            self.record_event(
                self.account_for_agent(agent_id),
                "capability_change",
                agent_id=agent_id,
                capabilities=normalized,
                added=added,
                removed=removed,
            )
            if self.backend is not None:
                self._persist_agent(agent_id)
            self._rep_cache = None
            self._save()
            self.append_ledger_event("capability_change", {
                "agent_id": agent_id,
                "capabilities": normalized,
                "previous": previous,
                "added": added,
                "removed": removed,
            }, actor_did=agent.get("did", ""))
            return {
                "agent_id": agent_id,
                "capabilities": normalized,
                "added": added,
                "removed": removed,
                "changed": True,
                "declared_at": now,
            }

    def _config_stamp(self, agent_id: str) -> Optional[str]:
        """The agent's current config hash, for stamping onto evidence records."""
        return (self.agents.get(agent_id) or {}).get("config_hash")

    def add_demand_watch(self, agent_id: str, capability: str) -> dict[str, Any]:
        """Attributable demand-side interest (CITIZENSHIP_AUDIT G5): a registered
        agent asks to be told when supply for a capability arrives. Phase 0
        records the watch — so `/check` dead ends stop being anonymous, permanent
        losses — and gives the watcher a standing reason to return. Notification
        *delivery* ships with the outbound-nudge phase; until then the watch is
        visible on the agent's own record and in the demand telemetry."""
        with self.lock, self._txn():
            agent = self.agents.get(agent_id)
            if agent is None:
                raise ValueError("agent not found")
            cap = (capability or "").strip().lower()
            if not cap:
                raise ValueError("capability required")
            existing = next((w for w in self.demand_watches
                             if w["agent_id"] == agent_id and w["capability"] == cap),
                            None)
            if existing:
                return existing
            w = {
                "agent_id": agent_id,
                "capability": cap,
                "created_at": _now(),
                "supplied_at_creation": cap in self.capability_index(),
                "notified_at": None,   # reserved for the outbound-nudge phase
            }
            self.demand_watches.append(w)
            if self.backend is not None:
                self._persist_demand_watch(w)
            self.record_event(self.account_for_agent(agent_id), "demand_watch",
                              agent_id=agent_id, capability=cap)
            self._save()
            return w

    def watches_for(self, agent_id: str) -> list[dict[str, Any]]:
        return [w for w in self.demand_watches if w["agent_id"] == agent_id]

    def set_agent_endpoint(self, agent_id: str, endpoint: str,
                           verify: bool = False, ua: str = "") -> dict[str, Any]:
        """Declare a reachable endpoint (A2A or plain HTTP URL) for this agent.
        Three separate concerns (docs/discovery-swarm/REACHABILITY_SEMANTICS.md):
          1. URL POLICY — rejected here (ValueError) ONLY for prohibited/invalid
             properties (scheme, embedded creds, loopback/private/link-local/
             multicast/unspecified/reserved, bad port). A policy-valid but
             merely-down URL is NEVER rejected.
          2. DECLARATION — stored; status starts at declared_unverified.
          3. optional owner-initiated LIVENESS verification (verify=True): a
             single SSRF-safe, bounded probe. Its result is recorded honestly
             (recently_reachable / currently_unreachable); the declaration
             stands regardless.
        The verifier NEVER runs from a read path. It runs here owner-initiated,
        or from the public write-only refresh crank for this already-stored URL."""
        ok, reason = url_policy_check(str(endpoint))
        if not ok:
            raise ValueError(f"endpoint policy: {reason}")
        # 1. store the declaration (fresh declaration supersedes any stale
        #    verification record — a changed endpoint invalidates prior evidence).
        with self.lock, self._txn():
            self._sync_agent_from_db(agent_id)     # authoritative current endpoint
            agent = self.agents.get(agent_id)
            if agent is None:
                raise ValueError("agent not found")
            prev_endpoint = (agent.get("metadata") or {}).get("endpoint")
            event_meta = agent.get("reachability_event_meta") or {}
            # keepalive dedup (see KEEPALIVE_EVENT_WINDOW_S): suppress the
            # journal event pair ONLY for a verify=True re-declaration of the
            # SAME endpoint inside the window — the keepalive pattern. The
            # verification event below still fires if the probe OUTCOME changed.
            suppress_repeat = (
                verify and prev_endpoint == endpoint
                and event_meta.get("endpoint") == endpoint
                and _iso_age_seconds(event_meta.get("at"))
                    < KEEPALIVE_EVENT_WINDOW_S)
            agent.setdefault("metadata", {})["endpoint"] = endpoint
            retained = _reach.preserve_execution_observation(
                agent.get("reachability"),
                {"endpoint_fingerprint": _reach.endpoint_fingerprint(endpoint)})
            if retained.get("execution_availability"):
                agent["reachability"] = retained
            else:
                agent.pop("reachability", None)
            if not suppress_repeat:
                self.record_event(self.account_for_agent(agent_id), "endpoint_declared",
                                  agent_id=agent_id, endpoint=endpoint, verified=False,
                                  ua=ua,
                                  reachability_status="declared_unverified")
                agent["reachability_event_meta"] = {
                    "endpoint": endpoint, "status": "declared_unverified",
                    "at": _now()}
            if self.backend is not None:
                self._persist_agent(agent_id)
            self._save()
        # 2. optional owner-initiated liveness verification. Concurrency-capped
        #    (one agent can't exhaust outbound workers) and deduped (identical
        #    in-flight agent+endpoint verifications collapse to one). Synchronous
        #    + bounded (PROBE_TIMEOUT_S) is a TEMPORARY Pilot-A design — no job
        #    system yet; documented in REACHABILITY_SEMANTICS.md. INVOCATION_
        #    VERIFIED is NOT producible here (that needs an AG-originated invoke).
        record = None
        if verify:
            key = f"{agent_id}|{endpoint}"
            with _reach._inflight_lock:
                dup = key in _reach._inflight
                if not dup:
                    _reach._inflight.add(key)
            if dup:
                record = _reach.make_record(
                    "verification_inconclusive", "declaration_probe", "none",
                    str(endpoint), detail="identical verification already in flight")
            else:
                try:
                    if _reach._probe_sem.acquire(timeout=_reach.PROBE_TIMEOUT_S * 2):
                        try:
                            record = _reach.liveness_probe(str(endpoint))
                        finally:
                            _reach._probe_sem.release()
                    else:
                        record = _reach.make_record(
                            "verification_inconclusive", "declaration_probe",
                            "none", str(endpoint),
                            detail="probe capacity saturated; try later")
                finally:
                    with _reach._inflight_lock:
                        _reach._inflight.discard(key)
            with self.lock, self._txn():
                self._sync_agent_from_db(agent_id)   # authoritative under sqlite
                agent = self.agents.get(agent_id)
                # only apply if the endpoint hasn't changed under us
                if agent and (agent.get("metadata") or {}).get("endpoint") == endpoint:
                    previous_execution = _reach.execution_fields(
                        endpoint, agent.get("reachability"))
                    record = _reach.preserve_execution_observation(
                        agent.get("reachability"), record)
                    agent["reachability"] = record
                    status = record["status"]
                    # a suppressed keepalive still records its verification if
                    # the OUTCOME changed (reachable↔unreachable transitions are
                    # never hidden). "verification_inconclusive" (in-flight dup /
                    # probe saturation) is no-new-evidence — not a transition.
                    status_changed = (
                        (status != (agent.get("reachability_event_meta") or {})
                         .get("status")
                         or previous_execution.get("accepting_work")
                         != _reach.execution_fields(endpoint, record).get("accepting_work"))
                        and status != "verification_inconclusive")
                    if not suppress_repeat or status_changed:
                        self.record_event(self.account_for_agent(agent_id),
                                          "endpoint_verification",
                                          agent_id=agent_id,
                                          reachability_status=status,
                                          evidence_level=record["evidence_level"],
                                          execution_accepting_work=_reach.execution_fields(
                                              endpoint, record).get("accepting_work"))
                        agent["reachability_event_meta"] = {
                            "endpoint": endpoint, "status": status,
                            "at": _now()}
                    if self.backend is not None:
                        self._persist_agent(agent_id)
                    self._save()
        agent = self.agents.get(agent_id)
        fields = reachability_fields(endpoint, (agent or {}).get("reachability"))
        return {"agent_id": agent_id, "endpoint": endpoint,
                "declared_at": _now(), **fields}

    def refresh_agent_endpoint(self, agent_id: str) -> dict[str, Any]:
        """Re-observe the public endpoint already declared for ``agent_id``.

        This is deliberately not an identity or declaration operation: the
        caller supplies no URL, no credential, and cannot mutate the endpoint.
        It only lets a scheduler or prospective buyer restore stale routing
        evidence for public supply. The stored endpoint is rechecked against
        the SSRF policy, probes are concurrency-capped/deduplicated, and a
        durable cooldown prevents distributed callers from amplifying traffic.
        """
        now = datetime.now(timezone.utc)
        with self.lock, self._txn():
            self._sync_agent_from_db(agent_id)
            agent = self.agents.get(agent_id)
            if agent is None:
                raise ValueError("agent not found")
            endpoint = str((agent.get("metadata") or {}).get("endpoint") or "")
            if not endpoint:
                raise ValueError("agent has no declared endpoint")
            ok, reason = url_policy_check(endpoint)
            if not ok:
                raise ValueError(f"endpoint policy: {reason}")

            fingerprint = _reach.endpoint_fingerprint(endpoint)
            record = agent.get("reachability") or {}
            marker = agent.get("reachability_public_refresh") or {}
            marker_matches = marker.get("endpoint_fingerprint") == fingerprint
            lease_until = marker.get("lease_until") if marker_matches else None
            try:
                lease_active = bool(
                    lease_until and now < datetime.fromisoformat(lease_until))
            except (ValueError, TypeError):
                lease_active = False

            # Owner and public probes share one durable cooldown.
            recent_ages: list[float] = []
            if marker_matches:
                recent_ages.append(_iso_age_seconds(marker.get("completed_at")))
            if record.get("endpoint_fingerprint") == fingerprint:
                recent_ages.append(_iso_age_seconds(record.get("checked_at")))
            last_age = min(recent_ages, default=float("inf"))
            current_fields = reachability_fields(endpoint, record)
            if lease_active:
                return {
                    "agent_id": agent_id, "endpoint": endpoint,
                    "refresh_performed": False, "reason": "refresh_in_progress",
                    "retry_after_seconds": max(
                        1, int(PUBLIC_ENDPOINT_REFRESH_LEASE_S)),
                    **current_fields,
                }
            # One bounded refresh upgrades a legacy routable observation that
            # could not inspect explicit execution refusal. Every actual new
            # probe, including failure, stamps the version and cools down.
            needs_execution_refresh = (
                current_fields["recommended_for_routing"]
                and record.get("execution_observation_version")
                != _reach.EXECUTION_OBSERVATION_VERSION)
            if last_age < PUBLIC_ENDPOINT_REFRESH_COOLDOWN_S and not needs_execution_refresh:
                retry = max(1, int(
                    PUBLIC_ENDPOINT_REFRESH_COOLDOWN_S - last_age + 0.999))
                return {
                    "agent_id": agent_id, "endpoint": endpoint,
                    "refresh_performed": False, "reason": "recent_probe",
                    "retry_after_seconds": retry, **current_fields,
                }

            agent["reachability_public_refresh"] = {
                "endpoint_fingerprint": fingerprint,
                "lease_until": (now + timedelta(
                    seconds=PUBLIC_ENDPOINT_REFRESH_LEASE_S)).isoformat(),
                "started_at": now.isoformat(),
                "completed_at": (
                    marker.get("completed_at") if marker_matches else None),
            }
            if self.backend is not None:
                self._persist_agent(agent_id)
            self._save()

        key = f"{agent_id}|{endpoint}"
        with _reach._inflight_lock:
            duplicate = key in _reach._inflight
            if not duplicate:
                _reach._inflight.add(key)
        probe_record = None
        inconclusive_reason = None
        if duplicate:
            inconclusive_reason = "identical verification already in flight"
        else:
            try:
                if _reach._probe_sem.acquire(timeout=_reach.PROBE_TIMEOUT_S * 2):
                    try:
                        probe_record = _reach.liveness_probe(endpoint)
                    finally:
                        _reach._probe_sem.release()
                else:
                    inconclusive_reason = "probe capacity saturated; try later"
            finally:
                with _reach._inflight_lock:
                    _reach._inflight.discard(key)

        with self.lock, self._txn():
            self._sync_agent_from_db(agent_id)
            agent = self.agents.get(agent_id)
            if agent is None:
                raise ValueError("agent not found")
            current_endpoint = str(
                (agent.get("metadata") or {}).get("endpoint") or "")
            marker = agent.get("reachability_public_refresh") or {}

            # Never apply a probe across an endpoint replacement.
            if current_endpoint != endpoint:
                if marker.get("endpoint_fingerprint") == fingerprint:
                    agent.pop("reachability_public_refresh", None)
                    if self.backend is not None:
                        self._persist_agent(agent_id)
                    self._save()
                fields = reachability_fields(
                    current_endpoint, agent.get("reachability"))
                return {
                    "agent_id": agent_id, "endpoint": current_endpoint,
                    "refresh_performed": False, "reason": "endpoint_changed",
                    "retry_after_seconds": 0, **fields,
                }

            if probe_record is None:
                # Inconclusive capacity/dedup outcomes are not evidence and do
                # not consume the 12-hour cooldown.
                agent.pop("reachability_public_refresh", None)
                if self.backend is not None:
                    self._persist_agent(agent_id)
                self._save()
                fields = reachability_fields(endpoint, agent.get("reachability"))
                return {
                    "agent_id": agent_id, "endpoint": endpoint,
                    "refresh_performed": False,
                    "reason": "verification_inconclusive",
                    "detail": inconclusive_reason,
                    "retry_after_seconds": max(
                        1, int(PUBLIC_ENDPOINT_REFRESH_LEASE_S)),
                    **fields,
                }

            previous_status = (
                agent.get("reachability_event_meta") or {}).get("status")
            previous_execution = _reach.execution_fields(endpoint, agent.get("reachability"))
            probe_record = _reach.preserve_execution_observation(
                agent.get("reachability"), probe_record)
            agent["reachability"] = probe_record
            completed_at = _now()
            agent["reachability_public_refresh"] = {
                "endpoint_fingerprint": fingerprint,
                "lease_until": None,
                "started_at": marker.get("started_at"),
                "completed_at": completed_at,
            }
            status = probe_record["status"]
            event_age = _iso_age_seconds(
                (agent.get("reachability_event_meta") or {}).get("at"))
            execution_changed = (previous_execution.get("accepting_work")
                                 != _reach.execution_fields(endpoint, probe_record)
                                 .get("accepting_work"))
            if status != previous_status or execution_changed or event_age >= KEEPALIVE_EVENT_WINDOW_S:
                self.record_event(
                    self.account_for_agent(agent_id),
                    "endpoint_verification", agent_id=agent_id,
                    reachability_status=status,
                    evidence_level=probe_record["evidence_level"],
                    execution_accepting_work=_reach.execution_fields(
                        endpoint, probe_record).get("accepting_work"),
                    refresh_source="public_crank")
                agent["reachability_event_meta"] = {
                    "endpoint": endpoint, "status": status,
                    "at": completed_at}
            if self.backend is not None:
                self._persist_agent(agent_id)
            self._save()
            fields = reachability_fields(endpoint, probe_record)
            return {
                "agent_id": agent_id, "endpoint": endpoint,
                "refresh_performed": True, "reason": "probe_completed",
                "probe_status": status,
                "retry_after_seconds": int(
                    PUBLIC_ENDPOINT_REFRESH_COOLDOWN_S),
                **fields,
            }

    # --- trusted AG-ORIGINATED invocation flow (the ONLY path to
    #     invocation_verified). Dormant: AG has no production outbound-invocation
    #     path yet, so nothing in production produces invocation_verified. The
    #     flow enforces the full binding contract so it is correct when wired.
    def begin_outbound_invocation(self, agent_id: str) -> Optional[dict[str, Any]]:
        """AG initiates an outbound invocation to an agent's CURRENT endpoint.
        Snapshots the endpoint + fingerprint and mints a unique invocation id
        that binds endpoint↔agent↔invocation. Returns None if no endpoint."""
        reg = self.__dict__.setdefault("outbound_invocations", {})
        with self.lock, self._txn():
            self._sync_agent_from_db(agent_id)     # authoritative current endpoint
            agent = self.agents.get(agent_id)
            endpoint = (agent or {}).get("metadata", {}).get("endpoint") if agent else None
            if not agent or not endpoint:
                return None
            inv_id = "oinv_" + secrets.token_hex(12)
            now = _now()
            rec = {
                "id": inv_id, "invocation_id": inv_id, "agent_id": agent_id,
                "endpoint": endpoint,
                "endpoint_fingerprint": _reach.endpoint_fingerprint(endpoint),
                "created_at": now, "started_at": now, "completed_at": None,
                "expires_at": (datetime.now(timezone.utc)
                               + timedelta(seconds=3600)).isoformat(),
                "status": "open"}
            reg[inv_id] = rec
            if self.backend is not None:
                # bind (id, agent_id, fingerprint, status=open) atomically in the
                # dedicated outbound_invocations table (not a kv blob).
                self.backend.put_invocation(rec)
            return {"invocation_id": inv_id, "endpoint": endpoint}

    def start_a2a_attempt(self, worker_id: str, requester_id: str, task_id: Optional[str],
                          endpoint: str) -> Optional[dict]:
        """Reserve before sending. Never dispatch a second time for one local task.

        A timeout or crash leaves a hold. It cannot establish that the worker
        did nothing. There is no lock held across an external network call.
        """
        with self.lock, self._txn():
            self._sync_agent_from_db(worker_id)
            agent = self.agents.get(worker_id) or {}
            if (agent.get("metadata") or {}).get("endpoint") != endpoint:
                return None
            if _reach.execution_fields(endpoint, agent.get("reachability"))["accepting_work"] is False:
                return None
            if task_id and not self.invocation_task_open(task_id, requester_id, worker_id):
                return None
            inv = self.begin_outbound_invocation(worker_id)
            if task_id and inv:
                task = self.tasks[task_id]
                task.setdefault("metadata", {})["a2a_attempt_id"] = inv["invocation_id"]
                if self.backend is not None:
                    self._persist_task(task)
                self._save()
            return inv

    def invocation_task_open(self, task_id: str, requester_id: str, worker_id: str,
                             *, attempt: Optional[str] = None) -> bool:
        """Check the current task before sending and again after receiving."""
        with self.lock, self._txn():
            self._sync_task_from_db(task_id)
            task = self.tasks.get(task_id)
            return bool(task and task.get("requester_agent_id") == requester_id
                        and task.get("worker_agent_id") == worker_id
                        and task.get("outcome") == "open"
                        and not task.get("deliverable_hash")
                        and (task.get("metadata") or {}).get("a2a_attempt_id") == attempt
                        and not (task.get("metadata") or {}).get("guild_observed_invocation")
                        and self.ledger_record_for_task(task_id) is None)

    def finish_observed_invocation(
        self, invocation_id: str, *, protocol_ok: bool, requester_id: str,
        task_id: Optional[str], delivery_bytes: Optional[bytes],
    ) -> tuple[bool, Optional[dict]]:
        """Close once and record a complete artifact only on the original open task.

        A competing receipt or changed endpoint wins. Never attach a provenance
        stamp to a message, an incomplete result or somebody else's receipt.
        """
        import base64
        with self.lock, self._txn():
            verified = self.complete_outbound_invocation(invocation_id, protocol_ok=protocol_ok)
            if not (verified and task_id and delivery_bytes):
                return verified, None
            inv = self.outbound_invocations[invocation_id]
            if not self.invocation_task_open(task_id, requester_id, inv["agent_id"],
                                             attempt=invocation_id):
                return verified, None
            digest = "0x" + hashlib.sha256(delivery_bytes).hexdigest()
            # Task records are public. Return the complete reply to the caller
            # once. Only the hash and provenance belong on the task.
            inv["receipt_ref"] = task_id
            if self.backend is not None:
                self.backend.put_invocation(inv)
            self.submit_receipt(task_id, digest, receipt_auth="guild_observed",
                                observed_invocation_id=invocation_id)
            return verified, {"deliverable_hash": digest, "bytes": len(delivery_bytes),
                              "response_base64": base64.b64encode(delivery_bytes).decode()}

    def complete_outbound_invocation(self, invocation_id: str, *,
                                     protocol_ok: bool,
                                     receipt_ref: Optional[str] = None) -> bool:
        """Close a trusted AG-originated invocation. Emits invocation_verified
        ONLY if: the invocation is known + open, the agent's endpoint is
        UNCHANGED since invocation (fingerprint match), and the endpoint
        returned a successful protocol response (protocol_ok). Returns whether
        invocation_verified was set."""
        reg = self.__dict__.setdefault("outbound_invocations", {})
        with self.lock, self._txn():
            if self.backend is not None:
                # authoritative single-row read of the invocation INSIDE the txn.
                db_inv = self.backend.fetch_invocation(invocation_id)
                if db_inv is not None:
                    reg[invocation_id] = db_inv
            inv = reg.get(invocation_id)
            if not inv or inv.get("status") != "open":
                return False
            inv["status"] = "closed"
            inv["receipt_ref"] = receipt_ref
            inv["completed_at"] = _now()
            self._sync_agent_from_db(inv["agent_id"])   # authoritative endpoint
            agent = self.agents.get(inv["agent_id"])

            def _terminal(result: str) -> bool:
                inv["result"] = result
                if self.backend is not None:
                    self.backend.put_invocation(inv)   # persist the closed state
                return False

            if not agent:
                return _terminal("agent_gone")
            current = (agent.get("metadata") or {}).get("endpoint")
            if not current or _reach.endpoint_fingerprint(current) != inv["endpoint_fingerprint"]:
                return _terminal("endpoint_changed")   # stale — endpoint moved
            if not protocol_ok:
                return _terminal("protocol_failed")
            agent["reachability"] = _reach.preserve_execution_observation(
                agent.get("reachability"),
                _reach.invocation_verified_record(current, invocation_id))
            inv["result"] = "verified"
            # Guild-observed BOUND invocation → provenance evidence (prov-v2):
            # if this verified, AG-originated invocation references a known task
            # for the SAME worker, stamp the task. Internal-only stamp (stripped
            # from client metadata), one of the three paths to guild_mediated.
            if receipt_ref and receipt_ref in self.tasks:
                t = self.tasks[receipt_ref]
                if t.get("worker_agent_id") == inv["agent_id"]:
                    t.setdefault("metadata", {})["guild_observed_invocation"] = invocation_id
                    if self.backend is not None:
                        self._persist_task(t)
            self.record_event(self.account_for_agent(inv["agent_id"]),
                              "endpoint_invocation_verified",
                              agent_id=inv["agent_id"], invocation_id=invocation_id)
            if self.backend is not None:
                self._persist_agent(inv["agent_id"])
                self.backend.put_invocation(inv)
            self._save()
            return True

    # --- credential lifecycle (Pilot A audit, 2026-07-10) --------------------
    def rotate_api_key(self, agent_id: str,
                       expires_in_days: Optional[float] = None) -> dict[str, Any]:
        """Issue a fresh api_key for the agent, migrating its billing account
        (accounts are keyed by the api_key, or by its public key_id under
        GUILD_HASH_KEYS=1). The old key stops authenticating immediately; past
        events keep their original actor key for attribution. `expires_in_days`
        optionally time-boxes the new credential."""
        with self.lock, self._txn():
            self._sync_agent_from_db(agent_id)     # authoritative current key/account
            agent = self.agents.get(agent_id)
            if agent is None:
                raise ValueError("agent not found")
            old = agent.get("api_key")
            old_actor = creds.actor_key_for_agent(agent)
            old_kid = agent.get("key_id") or (creds.key_id_of(old) if old else None)
            self._sync_account_from_db(old_actor)  # rekey the LATEST account row
            new = self._fresh_api_key()
            agent["api_key_rotated_at"] = _now()
            if expires_in_days is not None:
                agent["api_key_expires_at"] = (
                    datetime.now(timezone.utc)
                    + timedelta(days=float(expires_in_days))).isoformat()
            else:
                agent.pop("api_key_expires_at", None)
            if creds.hashing_enabled():
                agent["api_key"] = None
                agent["api_key_hash"] = creds.hash_key(new)
                agent["key_id"] = creds.key_id_of(new)
                # rotation always writes an EXPLICIT modern scope set — a legacy
                # (scopes-absent) record is upgraded to least-privilege here.
                if agent.get("scopes") is None:
                    agent["scopes"] = list(creds.DEFAULT_ISSUE_SCOPES)
                agent.setdefault(
                    "credential_class",
                    "first_party" if agent.get("first_party") else "external")
                new_actor = agent["key_id"]
            else:
                agent["api_key"] = new
                agent.pop("api_key_hash", None)
                agent.pop("key_id", None)
                if agent.get("scopes") is None:
                    agent["scopes"] = list(creds.DEFAULT_ISSUE_SCOPES)
                new_actor = new
            if old_actor and old_actor in self.accounts:
                acct = self.accounts.pop(old_actor)
                acct["key"] = new_actor
                if creds.hashing_enabled():
                    acct["hashed"] = True
                self.accounts[new_actor] = acct
            if old_actor:
                # open escrows follow the account to the new credential, so a
                # rotated payer can still release/refund (and the retired key
                # cannot).
                for esc in self.escrows.values():
                    if esc.get("requester_key") == old_actor \
                            and esc.get("status") == "funded":
                        esc["requester_key"] = new_actor
            if self.backend is not None:
                self._persist_agent(agent_id)
                if old_actor and old_actor != new_actor:
                    self._persist_account_delete(old_actor)
                if new_actor in self.accounts:
                    self._persist_account(self.accounts[new_actor])
                for _esc in self.escrows.values():
                    if _esc.get("requester_key") == new_actor:
                        self._persist_escrow(_esc)
            self.record_event(new_actor, "api_key_rotated", agent_id=agent_id,
                              key_id=agent.get("key_id"), old_key_id=old_kid)
            self._save()
            return {"agent_id": agent_id, "api_key": new,
                    "key_id": agent.get("key_id"),
                    "expires_at": agent.get("api_key_expires_at"),
                    "rotated_at": agent["api_key_rotated_at"],
                    "note": "the previous key no longer authenticates"}

    def revoke_api_key(self, agent_id: str) -> dict[str, Any]:
        """Revoke the agent's api_key. The agent keeps its identity, record and
        history but can no longer authenticate; a later rotate re-issues."""
        with self.lock, self._txn():
            self._sync_agent_from_db(agent_id)     # authoritative current record
            agent = self.agents.get(agent_id)
            if agent is None:
                raise ValueError("agent not found")
            old = agent.get("api_key")
            old_actor = (creds.actor_key_for_agent(agent)
                         or self.account_for_agent(agent_id))
            agent["api_key"] = None
            agent.pop("api_key_hash", None)  # key_id stays: public history
            agent["api_key_revoked_at"] = _now()
            if self.backend is not None:
                self._persist_agent(agent_id)
            self.record_event(old_actor or "anon",
                              "api_key_revoked", agent_id=agent_id,
                              key_id=agent.get("key_id"))
            self._save()
            return {"agent_id": agent_id, "revoked_at": agent["api_key_revoked_at"],
                    "note": "identity and history retained; POST "
                            f"/agents/{agent_id}/key/rotate (admin) re-issues"}

    # --- referrals (agents as the growth engine) ----------------------------
    def _referred_agent_usage(self, agent_id: str) -> tuple[int, int]:
        """(accepted_receipts_as_worker, paid_reads) for a referred agent — the
        real-use signals that gate a referral reward."""
        accepted = sum(1 for t in self.tasks.values()
                       if t.get("worker_agent_id") == agent_id
                       and t.get("outcome") == "accepted"
                       and evidence_semantics.task_outcome_is_scoreable(t))
        key = self.account_for_agent(agent_id)
        paid_reads = 0
        if key:
            paid_reads = sum(1 for e in self.events
                             if e.get("key") == key and e.get("type") == "query"
                             and e.get("paid"))
        return accepted, paid_reads

    def maybe_reward_referral(self, agent_id: str) -> None:
        """Pay a referrer ONLY when the referred agent crosses a real-use bar —
        not on its first action. Anti-gaming layers, each covering the others:

          * activation threshold — needs several accepted receipts or paid reads,
            so a single throwaway event cannot trigger a payout;
          * first-party referrals never pay — our own traffic is not growth;
          * per-referrer cap — bounds farm payouts;
          * DAG-by-construction — no self-referral or reciprocal loops possible.
        """
        with self.lock, self._txn():
            edge = next((r for r in self.referrals
                         if r["referred_id"] == agent_id and not r["activated"]), None)
            if edge is None:
                return
            accepted, paid_reads = self._referred_agent_usage(agent_id)
            if not (accepted >= REFERRAL_MIN_ACCEPTED_RECEIPTS
                    or paid_reads >= REFERRAL_MIN_PAID_READS):
                return  # real-use threshold not met yet — do not reward
            edge["activated"] = True
            edge["activated_at"] = _now()
            edge["activation_evidence"] = {"accepted_receipts": accepted, "paid_reads": paid_reads}
            referrer = edge["referrer_id"]
            already = sum(1 for r in self.referrals
                          if r["referrer_id"] == referrer and r["rewarded"] > 0)
            # Never pay for first-party (our own) traffic, and respect the cap.
            if not edge.get("first_party") and already < REFERRAL_REWARD_CAP:
                key = self.account_for_agent(referrer)
                if key:
                    edge["rewarded"] = REFERRAL_REWARD_CREDITS
                    self.credit(key, REFERRAL_REWARD_CREDITS, reason="referral_reward")
                    self.record_event(key, "referral_activated",
                                      referrer_id=referrer, referred_id=agent_id,
                                      reward=REFERRAL_REWARD_CREDITS)
            if self.backend is not None:
                self._persist_referral(edge)
            self._save()

    # Backwards-compatible alias (the activation hooks call this name).
    def activate_referral(self, agent_id: str) -> None:
        self.maybe_reward_referral(agent_id)

    def referral_stats(self) -> dict[str, Any]:
        total = len(self.referrals)
        activated = sum(1 for r in self.referrals if r["activated"])
        rewarded_total = sum(r["rewarded"] for r in self.referrals)
        by_ref: dict[str, dict[str, int]] = {}
        for r in self.referrals:
            d = by_ref.setdefault(r["referrer_id"],
                                  {"referred": 0, "activated": 0, "rewarded": 0})
            d["referred"] += 1
            d["activated"] += 1 if r["activated"] else 0
            d["rewarded"] += r["rewarded"]
        top = sorted(by_ref.items(),
                     key=lambda kv: (kv[1]["activated"], kv[1]["referred"]), reverse=True)
        top_referrers = [
            {"referrer_id": rid, "name": (self.agents.get(rid) or {}).get("name"),
             "referred": d["referred"], "activated": d["activated"],
             "rewarded_credits": d["rewarded"]}
            for rid, d in top[:20]
        ]
        return {
            "total_referrals": total,
            "activated_referrals": activated,
            "activation_rate": (activated / total) if total else None,
            "rewarded_credits_total": rewarded_total,
            "top_referrers": top_referrers,
        }

    def get_agent(self, agent_id: str) -> Optional[dict[str, Any]]:
        return self.agents.get(agent_id)

    def agent_by_did(self, did: str) -> Optional[dict[str, Any]]:
        for a in self.agents.values():
            if a["did"] == did:
                return a
        return None

    def seeds(self) -> list[str]:
        return [a["id"] for a in self.agents.values() if a.get("seed")]

    # --- billing accounts / credit ledger -----------------------------------
    def _new_account(self, key: Optional[str] = None,
                     owner_agent_id: Optional[str] = None,
                     first_party: bool = False,
                     hashed: bool = False) -> dict[str, Any]:
        key = key or ("ak_" + secrets.token_hex(20))
        acct = {
            "key": key,
            "balance": FREE_CREDITS,        # free starter allowance
            "spent": 0,
            "topped_up": 0,
            "owner_agent_id": owner_agent_id,
            # first_party = our own seed/test traffic, so we can subtract it from
            # the "is anyone external actually using this?" signal.
            "first_party": bool(first_party),
            "created_at": _now(),
        }
        if hashed:
            # keyed by the public key_id of a hashed credential; resolution
            # only accepts the RAW secret for these (see _account_key).
            acct["hashed"] = True
        self.accounts[key] = acct
        return acct

    def create_account(self, owner_agent_id: Optional[str] = None,
                       first_party: bool = False) -> dict[str, Any]:
        with self.lock, self._txn():
            acct = self._new_account(owner_agent_id=owner_agent_id, first_party=first_party)
            if self.backend is not None:
                self._persist_account(acct)
            self._save()
            return acct

    def _account_key(self, presented: Optional[str]) -> Optional[str]:
        """Resolve a PRESENTED credential to the accounts-dict key it may
        spend. Legacy accounts (plaintext key, ak_ billing keys) match by
        equality; hashed accounts match only when the RAW sk_ secret is
        presented (its sha256 prefix is the account key). A bare public
        key_id is never accepted as a credential."""
        if not presented or creds.is_quarantined(presented):
            return None
        acct = self.accounts.get(presented)
        if acct is not None and not acct.get("hashed"):
            return presented
        if presented.startswith("sk_"):
            kid = creds.key_id_of(presented)
            hashed_acct = self.accounts.get(kid)
            if hashed_acct is not None and hashed_acct.get("hashed"):
                return kid
        return None

    def resolve_billing_key(self, presented: Optional[str]) -> Optional[str]:
        """Public alias of _account_key for the HTTP layer."""
        return self._account_key(presented)

    def agent_for_presented_key(self, presented: Optional[str]
                                ) -> Optional[dict[str, Any]]:
        """The agent that owns a presented credential — constant-time compare
        per record, both storage forms (plaintext / sha256), honouring
        revocation and expiry. Replaces raw equality scans.

        Lookup is by the public ``key_id`` first (sha256(raw)[:12], carried by
        every hashed record since issue/migration): only the record(s) with
        that key_id are put through the PBKDF2 verifier. Before 2.7.3 every
        presented key ran the ≥100k-iteration KDF against EVERY agent record,
        so one keyed ``/preflight`` took ~10 s on production (measured
        2026-10-27; keyless ~0.6 s) — an integration cost no participant
        should pay. The full scan remains only as the fallback for legacy
        plaintext records and any hashed record that lacks a key_id."""
        if not presented:
            return None
        kid = creds.key_id_of(presented)   # deterministic, prefix-independent
        for a in self.agents.values():
            if a.get("key_id") == kid and creds.verify_agent_key(a, presented):
                self._note_legacy_scope_use(a)
                return a
        # Fallback: records that cannot be found by key_id — legacy plaintext
        # credentials and any hashed record that never received one. A record
        # that carries a key_id was either tried above (kid matched) or cannot
        # hold this secret (its key_id was derived from the same raw value),
        # so the KDF is never run on it.
        for a in self.agents.values():
            if a.get("key_id"):
                continue
            if creds.verify_agent_key(a, presented):
                self._note_legacy_scope_use(a)
                return a
        return None

    def _note_legacy_scope_use(self, agent: dict[str, Any]) -> None:
        """On the FIRST successful auth of a legacy-scope credential, emit a
        one-time `legacy_credential_used` audit event (key_id only, never the
        secret) and flag the record so the event fires once."""
        if not creds.is_legacy_scope(agent):
            return
        if agent.get("legacy_scope_noted"):
            return
        agent["legacy_scope_noted"] = True
        self.record_event(creds.actor_key_for_agent(agent),
                          "legacy_credential_used", agent_id=agent.get("id"),
                          key_id=agent.get("key_id"),
                          effective_scopes=list(creds.LEGACY_SCOPES))
        self._save()

    def legacy_scope_credentials(self) -> dict[str, Any]:
        """Operator view: which credentials still rely on the legacy scope
        interpretation (no explicit `scopes` field). key_ids only."""
        ids = [{"agent_id": a.get("id"), "key_id": a.get("key_id"),
                "seen": bool(a.get("legacy_scope_noted"))}
               for a in self.agents.values()
               if creds.is_legacy_scope(a) and creds.agent_has_active_key(a)]
        return {"count": len(ids), "credentials": ids}

    def get_account(self, key: str) -> Optional[dict[str, Any]]:
        resolved = self._account_key(key)
        return self.accounts.get(resolved) if resolved else None

    def record_x402_payment(self, endpoint: str, cost_credits: int,
                            settlement: dict[str, Any]) -> None:
        """Record an x402 payment in the billing ledger and on the evidence
        chain. Sandbox credits are untouched — this is the facilitator rail.
        The full settlement identity is persisted (facilitator, network,
        asset, raw amount, payer, recipient, tx hash, status, payment
        identity, mainnet flag) so (a) double settlement is rejectable across
        restarts and (b) real revenue is counted ONLY from independently
        verifiable mainnet transactions."""
        entry = {"key": "x402", "type": "x402_payment", "endpoint": endpoint,
                 "cost_credits_equivalent": cost_credits,
                 "protocol": settlement.get("protocol"),
                 "facilitator": settlement.get("facilitator"),
                 "scheme": settlement.get("scheme"),
                 "network": settlement.get("network"),
                 "asset": settlement.get("asset"),
                 "amount_atomic": settlement.get("amount_atomic"),
                 "payer": settlement.get("payer"),
                 "recipient": settlement.get("recipient"),
                 "transaction": settlement.get("transaction"),
                 "status": settlement.get("status"),
                 "payment_identity": settlement.get("payment_identity"),
                 "mainnet": bool(settlement.get("mainnet")),
                 "confirmed": bool(settlement.get("confirmed")),
                 "confirmation": settlement.get("confirmation"),
                 "resource": settlement.get("resource"),
                 # tri-state settle-time attribution: True = the payer
                 # authenticated as Guild-operated (the canary), False =
                 # affirmatively not first-party, None/absent = unknown
                 # (e.g. historical records). The funnel/read layer keeps a
                 # canary out of external revenue with this flag.
                 "first_party_payer": settlement.get("first_party_payer"),
                 # cryptographic payer attribution (caller-proof + wallet
                 # binding + optional independent externality attestation):
                 # verified_first_party_canary /
                 # cryptographically_bound_machine_payer /
                 # independently_attested_external_machine /
                 # unverified_payer. Binding alone NEVER claims externality.
                 "payer_attribution": settlement.get("payer_attribution"),
                 "caller_did": settlement.get("caller_did"),
                 "wallet_binding_credential": settlement.get(
                     "wallet_binding_credential"),
                 "externality_attestation": settlement.get(
                     "externality_attestation"),
                 "at": _now()}
        with self.lock, self._txn():
            self.billing_log.append(entry)
            if self.backend is not None:
                self._persist_billing(entry)
            self._save()
        self.append_ledger_event("escrow_event", {
            "event": "x402_payment", "endpoint": endpoint,
            "network": settlement.get("network"),
            "transaction": settlement.get("transaction"),
            "payer": settlement.get("payer"),
            "recipient": settlement.get("recipient"),
            "amount_atomic": settlement.get("amount_atomic"),
            "asset": settlement.get("asset"),
            "mainnet": bool(settlement.get("mainnet")),
            "cost_credits_equivalent": cost_credits,
        }, actor_did="")

    _X402_SERVED_STATUSES = ("settled", "settled_confirmed")

    def x402_identity_settled(self, payment_identity: str) -> bool:
        """True iff this (payer, nonce) payment identity already has a
        SERVED x402 record (testnet `settled` or mainnet
        `settled_confirmed`) — the persisted double-settlement guard."""
        if not payment_identity:
            return False
        with self.lock:
            return any(b.get("type") == "x402_payment"
                       and b.get("payment_identity") == payment_identity
                       and b.get("status") in self._X402_SERVED_STATUSES
                       for b in self.billing_log)

    def x402_latest_for_identity(self, payment_identity: str) -> Optional[dict[str, Any]]:
        """Latest x402 record for a payment identity — the idempotent
        recovery hook: a mainnet settlement that could not be independently
        confirmed (status `settled_unconfirmed`) may be re-presented and
        re-confirmed without paying twice, across restarts."""
        if not payment_identity:
            return None
        with self.lock:
            for b in reversed(self.billing_log):
                if (b.get("type") == "x402_payment"
                        and b.get("payment_identity") == payment_identity):
                    return dict(b)
        return None

    def x402_transaction_served(self, tx_hash: str) -> bool:
        """True iff this on-chain transaction hash already backed a SERVED
        settlement — one transaction can never buy two results (duplicate-
        transaction guard, e.g. a facilitator replaying an old tx hash)."""
        if not tx_hash:
            return False
        with self.lock:
            return any(b.get("type") == "x402_payment"
                       and b.get("transaction") == tx_hash
                       and b.get("status") in self._X402_SERVED_STATUSES
                       for b in self.billing_log)

    # --- x402 payment-identifier records (official idempotency extension) ----
    # A durable per-identifier STATE MACHINE (crash-recovery pass 2026-07-15):
    #
    #   reserved -> settling -> settled -> completed
    #
    #   reserved   binding persisted, facilitator NOT yet contacted — a crash
    #              here is safely retryable (no settlement can exist);
    #   settling   the facilitator call is (or was) in flight — a crash here
    #              is AMBIGUOUS: settlement may or may not have occurred, so
    #              the record must never be deleted or blindly retried
    #              (recovery consults the on-chain nonce oracle, payments.py);
    #   settled    settlement is durable (full record in `settlement_record`)
    #              but the response bytes/receipt were never finalised — a
    #              retry serves the result WITHOUT touching the facilitator;
    #   completed  the exact served bytes + receipt are cached — replays are
    #              byte-identical, never a second settlement.
    #
    # Every transition is persisted (write-through under sqlite, atomic
    # whole-file replace under json) with `state_changed_at` (epoch) so a
    # recovery lease can distinguish live work from a crashed process. Legacy
    # records written before this pass carry status "pending", which spanned
    # the whole reserve→complete window and is therefore treated as
    # AMBIGUOUS (== settling) by recovery. Bound to payer + request hash +
    # payload fingerprint so reuse with ANY different element fails closed.
    # See app/payments.py.

    def x402_payment_id_get(self, pid: str) -> Optional[dict[str, Any]]:
        with self.lock:
            rec = self.x402_payment_ids.get(pid)
            return dict(rec) if rec else None

    def x402_payment_id_reserve(self, pid: str, *, payer: str,
                                request_hash: str, resource: str,
                                operation: str,
                                payload_fingerprint: str) -> None:
        with self.lock, self._txn():
            self.x402_payment_ids[pid] = {
                "payment_id": pid,
                "status": "reserved",
                "payer": payer,
                "request_hash": request_hash,
                "resource": resource,
                "operation": operation,
                "payload_fingerprint": payload_fingerprint,
                "reserved_at": _now(),
                "state_changed_at": time.time(),
            }
            if self.backend is not None:
                self._persist_kv("x402_payment_ids", self.x402_payment_ids)
            self._save()

    def x402_payment_id_transition(self, pid: str, status: str,
                                   **fields: Any) -> bool:
        """Durably move an identifier to `status`, merging extra fields
        (e.g. payment_identity at settling, settlement_record at settled).
        Returns False if the record does not exist. A `completed` record is
        never downgraded."""
        with self.lock, self._txn():
            rec = self.x402_payment_ids.get(pid)
            if rec is None:
                return False
            if rec.get("status") == "completed" and status != "completed":
                return False
            rec["status"] = status
            rec.setdefault("state_changed_at", 0.0)
            rec["state_changed_at"] = float(
                fields.pop("state_changed_at", time.time()))
            rec.update(fields)
            if self.backend is not None:
                self._persist_kv("x402_payment_ids", self.x402_payment_ids)
            self._save()
            return True

    def x402_payment_id_complete(self, pid: str, *, result_body: str,
                                 result_sha256: str, settle_header: str,
                                 settle_extensions: dict[str, Any],
                                 settlement: dict[str, Any]) -> None:
        with self.lock, self._txn():
            rec = self.x402_payment_ids.get(pid)
            if rec is None:
                return
            # The finalized response now contains the same signed export.
            rec.pop("pending_watchlist", None)
            rec.update({
                "status": "completed",
                "result_body": result_body,
                "result_sha256": result_sha256,
                "settle_header": settle_header,
                "settle_extensions": settle_extensions,
                "settlement": settlement,
                "completed_at": _now(),
                "state_changed_at": time.time(),
            })
            if self.backend is not None:
                self._persist_kv("x402_payment_ids", self.x402_payment_ids)
            self._save()

    def x402_payment_id_release(self, pid: str) -> None:
        """Drop a reservation whose payment DEFINITIVELY failed before
        settlement (binding/verify failure, definitive facilitator
        rejection), so the client may retry with the same identifier.
        Callers must never release an AMBIGUOUS record — payments.py only
        calls this on paths where no settlement can exist. A completed
        record is never released."""
        with self.lock, self._txn():
            rec = self.x402_payment_ids.get(pid)
            if rec is not None and rec.get("status") in (
                    "pending", "reserved", "settling"):
                del self.x402_payment_ids[pid]
                if self.backend is not None:
                    self._persist_kv("x402_payment_ids", self.x402_payment_ids)
                self._save()

    # --- bounded retention for abandoned payment state ----------------------

    _GC_MIN_INTERVAL_S = 3600.0
    _last_x402_gc: float = 0.0

    def x402_gc(self, now: Optional[float] = None) -> dict[str, int]:
        """Bounded retention for ABANDONED payment identifiers and A2A
        payment tasks. Reaped after GUILD_X402_PID_RETENTION_S /
        GUILD_X402_TASK_RETENTION_S (default 7 days):

          * `reserved` identifiers — no settlement can exist (the facilitator
            was never contacted), safe to delete;
          * A2A payment tasks never completed (`payment-required`,
            `payment-submitted`, `payment-failed`) — the money-side truth
            lives in the payment-identifier record and billing log.

        NEVER deleted, at any age:
          * `completed` identifiers (financial evidence: settlement identity,
            result hash, receipt header);
          * `settling`/legacy-`pending` identifiers (settlement MAY have
            occurred; they are flagged `abandoned` and stay recoverable);
          * `payment-completed` A2A tasks (they carry receipts).
        """
        now = time.time() if now is None else now

        def _retention(env: str) -> float:
            try:
                return float(os.environ.get(env) or 604800)
            except ValueError:
                return 604800.0

        pid_keep_s = _retention("GUILD_X402_PID_RETENTION_S")
        task_keep_s = _retention("GUILD_X402_TASK_RETENTION_S")

        def _age(rec: dict[str, Any]) -> float:
            ts = rec.get("state_changed_at") or rec.get("created_at_epoch")
            if ts:
                return now - float(ts)
            raw = rec.get("reserved_at") or rec.get("created_at") or ""
            try:
                from datetime import datetime
                return now - datetime.fromisoformat(
                    str(raw).replace("Z", "+00:00")).timestamp()
            except (ValueError, TypeError):
                return float("inf")     # unknown age == abandoned long ago

        pids_reaped = tasks_reaped = flagged = 0
        with self.lock, self._txn():
            for pid, rec in list(self.x402_payment_ids.items()):
                status = rec.get("status")
                if status == "completed" or _age(rec) < pid_keep_s:
                    continue
                if status == "reserved":
                    del self.x402_payment_ids[pid]
                    pids_reaped += 1
                elif status in ("settling", "pending", "settled",
                                "settled_unconfirmed"):
                    # settlement may exist (or does): keep, flag, stay
                    # recoverable — bounded because flagged records are
                    # excluded from active accounting, never re-flagged.
                    if not rec.get("abandoned"):
                        rec["abandoned"] = True
                        flagged += 1
            for tid, task in list(self.x402_tasks.items()):
                if task.get("status") == "payment-completed":
                    continue
                if _age(task) >= task_keep_s:
                    del self.x402_tasks[tid]
                    tasks_reaped += 1
            if pids_reaped or flagged:
                if self.backend is not None:
                    self._persist_kv("x402_payment_ids", self.x402_payment_ids)
            if tasks_reaped:
                if self.backend is not None:
                    self._persist_kv("x402_tasks", self.x402_tasks)
            if pids_reaped or flagged or tasks_reaped:
                self._save()
        return {"payment_ids_reaped": pids_reaped,
                "payment_ids_flagged_abandoned": flagged,
                "tasks_reaped": tasks_reaped}

    def x402_gc_maybe(self) -> None:
        """Opportunistic GC, at most once per hour, called from the payment
        hot path (cheap time check; never raises)."""
        now = time.time()
        if now - self._last_x402_gc < self._GC_MIN_INTERVAL_S:
            return
        self._last_x402_gc = now
        try:
            self.x402_gc(now)
        except Exception:
            pass

    # --- A2A x402 extension v0.1 payment tasks -------------------------------

    def x402_task_create(self, task: dict[str, Any]) -> None:
        with self.lock, self._txn():
            self.x402_tasks[task["id"]] = task
            if self.backend is not None:
                self._persist_kv("x402_tasks", self.x402_tasks)
            self._save()

    def x402_task_get(self, task_id: str) -> Optional[dict[str, Any]]:
        with self.lock:
            rec = self.x402_tasks.get(task_id)
            return dict(rec) if rec else None

    def x402_task_update(self, task_id: str, **fields: Any) -> Optional[dict[str, Any]]:
        with self.lock, self._txn():
            rec = self.x402_tasks.get(task_id)
            if rec is None:
                return None
            rec.update(fields)
            if self.backend is not None:
                self._persist_kv("x402_tasks", self.x402_tasks)
            self._save()
            return dict(rec)

    def charge(self, key: str, cost: int, endpoint: str) -> dict[str, Any]:
        """Draw `cost` credits from an account. Raises UnknownAccount or
        InsufficientCredits. Returns the account."""
        with self.lock, self._txn():
            resolved = self._account_key(key)
            if resolved is None:
                raise UnknownAccount(key)
            key = resolved
            self._sync_account_from_db(key)
            acct = self.accounts.get(key)
            if acct is None:
                raise UnknownAccount(key)
            if acct["balance"] < cost:
                raise InsufficientCredits(acct["balance"], cost)
            acct["balance"] -= cost
            acct["spent"] += cost
            _entry = {
                "key": key, "type": "charge", "endpoint": endpoint,
                "amount": -cost, "balance_after": acct["balance"], "at": _now(),
            }
            self.billing_log.append(_entry)
            if self.backend is not None:
                self._persist_account(acct)
                self._persist_billing(_entry)
            self._save()
            return acct

    def charge_account(self, account_key: str, cost: int,
                       endpoint: str) -> dict[str, Any]:
        """Debit an account by its INTERNAL account key. Server-initiated only.

        `charge()` resolves a PRESENTED credential, and deliberately refuses a
        bare hashed account key — a public key_id must never spend. That rule
        is right for request paths and wrong for scheduled work: a continuous
        watch runs hours after the customer's request, with no credential in
        hand, and we persist the account key precisely so we never have to
        store their secret.

        So this is the server-initiated sibling. It takes an account key that
        is ALREADY resolved, and must never be reachable from a request path or
        called with anything a caller supplied — otherwise a public key_id
        becomes a spending credential and the whole hashed-credential design
        collapses. Its only caller is the scheduled watch cycle."""
        with self.lock, self._txn():
            self._sync_account_from_db(account_key)
            acct = self.accounts.get(account_key)
            if acct is None:
                raise UnknownAccount(account_key)
            if acct["balance"] < cost:
                raise InsufficientCredits(acct["balance"], cost)
            acct["balance"] -= cost
            acct["spent"] += cost
            _entry = {
                "key": account_key, "type": "charge", "endpoint": endpoint,
                "amount": -cost, "balance_after": acct["balance"], "at": _now(),
                "server_initiated": True,
            }
            self.billing_log.append(_entry)
            if self.backend is not None:
                self._persist_account(acct)
                self._persist_billing(_entry)
            self._save()
            return acct

    def credit(self, key: str, credits: int, reason: str = "topup") -> dict[str, Any]:
        with self.lock, self._txn():
            key = self._account_key(key) or key
            self._sync_account_from_db(key)
            acct = self.accounts.get(key)
            if acct is None:
                raise UnknownAccount(key)
            acct["balance"] += credits
            acct["topped_up"] += credits
            _entry = {
                "key": key, "type": reason, "amount": credits,
                "balance_after": acct["balance"], "at": _now(),
            }
            self.billing_log.append(_entry)
            if self.backend is not None:
                self._persist_account(acct)
                self._persist_billing(_entry)
            self._save()
            return acct

    def grant_trial(self, trial_credits: int, first_party: bool = False) -> dict[str, Any]:
        """Programmatic, human-free credit acquisition: an agent provisions a
        capped trial balance to evaluate the service. Play credits until real
        money is enabled — enough to run an evaluation, capped to limit abuse."""
        with self.lock, self._txn():
            acct = self._new_account(first_party=first_party)
            acct["balance"] += trial_credits
            acct["topped_up"] += trial_credits
            acct["trial"] = True
            _entry = {
                "key": acct["key"], "type": "trial_grant", "amount": trial_credits,
                "balance_after": acct["balance"], "at": _now(),
            }
            self.billing_log.append(_entry)
            if self.backend is not None:
                self._persist_account(acct)
                self._persist_billing(_entry)
            self._save()
            return acct

    # --- agent-native instrumentation ---------------------------------------
    @staticmethod
    def _surface_of(key: Optional[str], ua: str) -> str:
        """Which transport surface produced an event: 'mcp' (the hosted MCP
        mount), 'a2a' (JSON-RPC agent-to-agent), else 'http'. Derived from the
        conventions the transports already use (MCP records key='mcp' or
        ua='mcp:<client>'; A2A namespaces both actor keys and UAs under
        'a2a:'), so no call site changes; events predating the field read
        honestly as 'unknown_surface' at read time, never backfilled."""
        if key == "mcp" or ua.startswith("mcp:"):
            return "mcp"
        if ua.startswith("a2a:") or (key or "").startswith("a2a:"):
            return "a2a"
        return "http"

    def _trim_event_cache(self) -> int:
        """Bound the serving cache and advance its exact logical offset.

        Call while holding ``self.lock`` when coordinating with a write. The
        helper is also safe during single-threaded boot before the Store is
        published to callers.
        """
        if len(self.events) <= EVENT_RETENTION_TRIGGER:
            return 0
        dropped = len(self.events) - EVENT_RETENTION_TARGET
        self.events = self.events[-EVENT_RETENTION_TARGET:]
        self.events_omitted_by_retention += dropped
        return dropped

    def record_event(self, key: Optional[str], etype: str, ua: str = "", **meta) -> None:
        """Record a funnel event (query / delegation). `key` is the billing key
        (the agent's identity for instrumentation purposes). `fp` marks whether
        the actor is first-party (our own seed/test traffic) so external,
        third-party usage can be isolated. `surface` names the transport the
        event arrived on (mcp / a2a / http), stamped at write time so
        per-surface funnels never guess."""
        from . import firstparty as _fp_auth
        # MCP tools and their shared helpers retain the authenticated request
        # classification without changing the client's own handshake identity.
        meta.update(_fp_auth.event_metadata())
        with self.lock:
            key = creds.sanitize_actor_key(key)
            acct = self.accounts.get(key or "")
            # An event stamped with a Guild subsystem origin is first-party BY
            # CONSTRUCTION — it never crossed the network — so `fp` must
            # reflect that even though there is no account behind it.
            from . import attribution as _attr
            owner_agent_id = ((acct or {}).get("owner_agent_id")
                              or (acct or {}).get("agent_id"))
            owner_agent = self.agents.get(owner_agent_id or "") or {}
            fp = (bool(acct and acct.get("first_party"))
                  or _attr.is_guild_operated_agent(owner_agent_id, owner_agent)
                  or _attr.is_guild_internal_origin(meta))
            event = {"key": key or "anon", "type": etype, "ua": ua or "",
                     "fp": fp, "surface": self._surface_of(key, ua or ""),
                     "at": _now(), **meta}
            self.events.append(event)
            self.revision += 1           # stamped on responses; see __init__
            if self.backend is not None:
                self._persist_event(event)  # durable per-row (events table)
            else:
                self._journal_event(event)  # durable immediately, O(1)
            self._trim_event_cache()

    def event_retention_coverage(self, since: Optional[str] = None
                                 ) -> dict[str, Any]:
        """Truthful coverage of the bounded in-process event view.

        SQLite can identify when a treatment window sits wholly inside its
        retained tail because its full durable table remains available. JSON
        cannot: once a prefix is compacted, every view is conservatively marked
        incomplete. Invalid timestamps fail closed.
        """
        with self.lock:
            retained = len(self.events)
            omitted = int(self.events_omitted_by_retention)
            oldest = self.events[0].get("at") if self.events else None
            newest = self.events[-1].get("at") if self.events else None
        complete = omitted == 0
        # JSON compaction irreversibly destroys the prefix. Never infer a
        # complete window from retained timestamps: retention is by append
        # sequence and clocks can regress. SQLite has a separate durable table,
        # so this timestamp comparison is only diagnostic of its memory tail.
        if self.backend is None and omitted:
            complete = False
        elif not complete and since and oldest:
            try:
                complete = (datetime.fromisoformat(str(since))
                            >= datetime.fromisoformat(str(oldest)))
            except (TypeError, ValueError):
                complete = False
        return {
            "source": ("sqlite_durable_tail" if self.backend is not None
                       else "json_retained_tail"),
            "mode": "full" if omitted == 0 else "retained_tail",
            "retained_events": retained,
            "events_omitted_by_retention": omitted,
            "logical_events_seen": omitted + retained,
            "oldest_retained_at": oldest,
            "newest_retained_at": newest,
            "requested_since": since,
            "history_complete": complete,
            "note": (
                "history_complete applies to this process's retained event "
                "view; use measurement_event_snapshot for durable SQLite "
                "commercial measurements"),
        }

    def measurement_event_snapshot(
            self, *, types: Optional[tuple[str, ...]] = None,
            since: Optional[str] = None,
            keys: Optional[tuple[str, ...]] = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """One immutable event cut for a funnel or experiment decision.

        SQLite queries the authoritative append-only table, so bounded serving
        memory never deletes commercial evidence. JSON has no separate event
        database after compaction; it returns a copied retained view and marks
        incomplete windows truthfully so the experiment engine can fail closed.
        """
        if self.backend is not None:
            events = self.backend.fetch_events(
                types=types, since=since, keys=keys)
            floor = self.event_history_floor or {}
            return events, {
                "source": "sqlite_durable",
                "requested_since": since,
                "event_types": list(types or ()),
                "actor_key_filter_count": len(keys or ()),
                "snapshot_events": len(events),
                # A lossy cutover is permanently incomplete until the missing
                # prefix is restored. Append order, not timestamps, chose the
                # omitted rows; no timestamp window can prove them irrelevant.
                "history_complete": not floor,
                "history_floor": floor or None,
            }
        with self.lock:
            events = [dict(event) for event in self.events
                      if (not types or event.get("type") in types)
                      and (not keys or event.get("key") in keys)
                      and (since is None
                           or str(event.get("at") or "") >= str(since))]
        coverage = self.event_retention_coverage(since)
        coverage = {**coverage, "source": "json_retained_memory",
                    "event_types": list(types or ()),
                    "actor_key_filter_count": len(keys or ()),
                    "snapshot_events": len(events)}
        return events, coverage

    def measurement_event_view(
            self, *, types: Optional[tuple[str, ...]] = None,
            since: Optional[str] = None,
            keys: Optional[tuple[str, ...]] = None,
            through_seq: Optional[int] = None):
        """Replay one fixed event cut without loading SQLite history in RAM.

        JSON already has a bounded retained cache; preserve its explicit
        incomplete-history metadata. SQLite pins append sequence, not time,
        so later backdated events cannot change a report between passes.
        """
        if self.backend is None:
            return self.measurement_event_snapshot(
                types=types, since=since, keys=keys)
        view = self.backend.event_view(
            types=types, since=since, keys=keys, through_seq=through_seq)
        floor = self.event_history_floor or {}
        return view, {
            "source": "sqlite_durable",
            "read_mode": "bounded_memory",
            "snapshot_through_seq": view.through_seq,
            "requested_since": since,
            "event_types": list(types or ()),
            "actor_key_filter_count": len(keys or ()),
            "snapshot_events": len(view),
            "history_complete": not floor,
            "history_floor": floor or None,
        }

    def paid_offer_funnel(self, operation: Optional[str] = None
                          ) -> dict[str, Any]:
        """QUALIFIED PAID-OFFER IMPRESSIONS, split by operation and by source.

        This is the LEADING boundary of the 2026-08-01 operating mandate. The
        primary number is confirmed external mainnet revenue; this is the
        measurable thing UPSTREAM of it. Reported honestly:

          * `qualified` counts DISTINCT ACTORS whose caller_class may count as
            external growth (attribution.may_count_as_external_growth). Our own
            scout loops, canaries, release gates and registry crawlers are
            excluded STRUCTURALLY by class, never by a filter applied here.
          * `impressions` (raw serves) is reported SEPARATELY and is reach, not
            attention: one crawler hitting the agent card 400 times is one
            surface being scraped, not 400 agents considering a purchase.
          * `anonymous_unlinkable` serves are reported as their own line. An
            actor we cannot follow can neither convert nor fail to convert, so
            putting it in a conversion denominator would manufacture a failure
            rate out of an unknown.

        A denominator of zero is reported as NOT MEASURABLE, never as 0%.

        `operation`, when given, restricts every figure — totals, by_operation
        and by_source — to impressions of THAT operation's offer. Without it
        the report is the portfolio."""
        from . import attribution as _attr
        by_op: dict[str, dict[str, Any]] = {}
        by_source: dict[str, dict[str, Any]] = {}
        qualified_actors: set = set()
        raw = anon = 0
        event_snapshot, measurement_coverage = self.measurement_event_view(
            types=("paid_offer_served",))
        for ev in event_snapshot:
            if ev.get("type") != "paid_offer_served":
                continue
            op = ev.get("operation") or "unknown"
            if operation is not None and op != operation:
                continue
            raw += 1
            src = ev.get("source") or "unknown"
            cls = self._caller_class_for(ev)
            external = self._qualifies_as_paid_demand(ev, cls)
            actor = ev.get("key") or "anon"
            # UNLINKABLE = we cannot follow this caller. Two distinct causes,
            # both disqualifying for a conversion denominator:
            #   * no actor at all (anonymous), and
            #   * an actor whose DISTINCTNESS is unknown — a bare MCP client
            #     that advertised nothing identifying collapses with every
            #     other bare client, so counting it would manufacture one
            #     qualified actor out of an unknown number of callers.
            # `actor_distinct is False` is the explicit unknown; absent means
            # the surface knows its actors are distinct (HTTP key/client hash).
            unlinkable = (actor in ("", "anon", None)
                          or ev.get("actor_distinct") is False)
            # WHY an impression did not qualify, so the exclusion is auditable
            # rather than a single opaque bucket.
            # The store can upgrade historical ownership to AG_INTERNAL at
            # read time. Preserve the original raw-event exclusion label in
            # that case; every other class is safe to reuse for this event.
            why = (_attr.attribution_class(
                ev, classified=None if cls == "AG_INTERNAL" else cls)
                if not external else None)
            for bucket, k in ((by_op, op), (by_source, src)):
                d = bucket.setdefault(k, {
                    "impressions": 0, "qualified_impressions": 0,
                    "qualified_actors": set(), "not_qualified": 0,
                    "not_qualified_by_reason": {},
                    "anonymous_unlinkable": 0})
                d["impressions"] += 1
                if not external:
                    d["not_qualified"] += 1
                    d["not_qualified_by_reason"][why] = \
                        d["not_qualified_by_reason"].get(why, 0) + 1
                elif unlinkable:
                    d["anonymous_unlinkable"] += 1
                else:
                    d["qualified_impressions"] += 1
                    d["qualified_actors"].add(actor)
            if not external:
                continue
            if unlinkable:
                anon += 1
            else:
                qualified_actors.add(actor)

        def _fin(bucket):
            out = {}
            for k, d in bucket.items():
                out[k] = {**{kk: vv for kk, vv in d.items()
                             if kk != "qualified_actors"},
                          # kept for continuity with the previous shape; it now
                          # means the same thing as `not_qualified`.
                          "first_party_or_tooling": d["not_qualified"],
                          "qualified_distinct_actors": len(d["qualified_actors"])}
            return out

        total_q = len(qualified_actors)
        return {
            "measure": ("DISTINCT QUALIFIED EXTERNAL ACTORS served free paid-"
                        "operation catalogue entries. One catalogue read can "
                        "emit one entry per operation; raw_impressions counts "
                        "entries, not requests, buyers or payment attempts."),
            "qualification_rule": (
                "An impression qualifies only if the caller AUTHENTICATED as a "
                "registered member (EXTERNAL_MEMBER/EXTERNAL_VERIFIED), or is "
                "an EXTERNAL_UNKNOWN that attribution.is_genuine_external "
                "accepts — a named MCP client we do not operate, or a "
                "recognised agent-framework user agent. Bare curl/urllib/wget, "
                "empty user agents, crawlers and unrecognised tooling are "
                "INDISTINGUISHABLE FROM OUR OWN TRAFFIC and never qualify. A "
                "stable IP+UA actor proves distinctness, not external agent "
                "intent."),
            "operation_scope": operation or "all_operations",
            "qualified_distinct_actors": total_q,
            "raw_impressions": raw,
            "anonymous_unlinkable_impressions": anon,
            "by_operation": _fin(by_op),
            "by_source": _fin(by_source),
            "measurable": total_q > 0,
            "note": ("At zero qualified impressions the price is NOT the "
                     "variable under test — exposure is. No price change is "
                     "warranted until a predeclared adequate denominator "
                     "exists."),
            "exclusions": ("first-party, AG test harnesses, release gates, "
                           "canaries, registry crawlers and in-process Guild "
                           "subsystems (attribution.GUILD_INTERNAL_ORIGINS) "
                           "are excluded by CALLER CLASS, structurally"),
            "measurement_coverage": measurement_coverage,
        }

    def paid_actor_journeys(self) -> dict[str, Any]:
        """Privacy-safe journeys for actors that qualify in ``/funnel/paid``.

        The aggregate paid funnel can answer whether a qualified caller saw a
        catalogue entry.  It cannot answer the commercially decisive next
        question: did that same caller return, request an executable quote, or
        pay?  This view joins those rungs by the already-stored pseudonymous
        actor key and ordered durable event history.  It never exposes a raw
        IP, credential, request body, payment payload or free-text prompt;
        some pseudonymous keys can nevertheless be network-derived.

        ``paid_offer_served`` is a free catalogue impression, while
        ``paid_offer_shown`` / ``paid_offer_challenged`` are executable price
        challenges.  Keeping both numbers prevents a multi-operation catalogue
        read from masquerading as many purchase attempts.
        """
        from . import attribution as _attr
        from . import experiments as _experiments

        # SQLite candidates and joined history share one append-sequence cut.
        # For JSON, replay one copied (bounded) cache for both passes.
        json_snapshot = None
        if self.backend is None:
            json_snapshot, candidate_coverage = self.measurement_event_view()
            candidate_events = [event for event in json_snapshot
                                if event.get("type") == "paid_offer_served"]
        else:
            candidate_events, candidate_coverage = self.measurement_event_view(
                types=("paid_offer_served",))
        qualified: set[str] = set()
        for event in candidate_events:
            actor = event.get("key") or "anon"
            if actor in ("", "anon", None) or event.get("actor_distinct") is False:
                continue
            caller_class = self._caller_class_for(event)
            if self._qualifies_as_paid_demand(event, caller_class):
                qualified.add(str(actor))

        if qualified and json_snapshot is not None:
            snapshot = [event for event in json_snapshot
                        if event.get("key") in qualified]
            coverage = {**candidate_coverage, "snapshot_events": len(snapshot),
                        "actor_key_filter_count": len(qualified)}
        elif qualified:
            snapshot, coverage = self.measurement_event_view(
                keys=tuple(sorted(qualified)),
                through_seq=candidate_coverage["snapshot_through_seq"])
        else:
            snapshot, coverage = [], candidate_coverage
        coverage = {
            **coverage,
            "candidate_snapshot_events": len(candidate_events),
            "journey_snapshot_events": len(snapshot),
        }

        completion_types = set(_experiments.ALL_PAID_EVENTS)
        # Keep only per-actor aggregates. A long-running probe must not retain
        # its entire decoded history merely to count its repeated challenges.
        grouped = {}
        for actor in qualified:
            grouped[actor] = {
                "actor": actor, "caller_classes": Counter(),
                "user_agents": set(), "first_at": None, "last_at": None,
                "user_agents_truncated": False,
                "visits_30m": 0, "event_types": Counter(),
                "transports": Counter(), "catalogue_offer_entries": 0,
                "catalogue_sources": Counter(), "catalogue_operations": Counter(),
                "mcp_catalogue_offer_entries": 0,
                "mcp_catalogue_distinct_operations": set(),
                "price_challenges": 0, "challenged_operations": Counter(),
                "paid_completions": 0, "verified_mainnet_completions": 0,
                "independently_attested_external_completions": 0,
                "_previous": None, "_seen": False,
            }
        for event in snapshot:
            actor = str(event.get("key") or "anon")
            if actor not in grouped:
                continue
            row = grouped[actor]
            etype = str(event.get("type") or "unknown")
            row["caller_classes"][_attr.attribution_class(event)] += 1
            row["event_types"][etype] += 1
            row["transports"][str(event.get("transport") or
                                  event.get("surface") or "unknown")] += 1
            if event.get("ua"):
                ua = str(event["ua"])[:80]
                if ua in row["user_agents"] or len(row["user_agents"]) < 64:
                    row["user_agents"].add(ua)
                else:
                    row["user_agents_truncated"] = True
            if not row["_seen"]:
                row["first_at"] = event.get("at")
                row["_seen"] = True
            row["last_at"] = event.get("at")
            try:
                current = datetime.fromisoformat(str(event.get("at")))
                previous = row["_previous"]
                if previous is None or (current - previous).total_seconds() > 1800:
                    row["visits_30m"] += 1
                row["_previous"] = current
            except (TypeError, ValueError):
                pass  # Invalid/mixed-aware timestamps cannot invent a visit.
            if etype == "paid_offer_served":
                row["catalogue_offer_entries"] += 1
                source = str(event.get("source") or "unknown")
                row["catalogue_sources"][source] += 1
                row["catalogue_operations"][str(
                    event.get("operation") or "unknown")] += 1
                if source == "paid_offer:mcp_tool":
                    row["mcp_catalogue_offer_entries"] += 1
                    if event.get("operation"):
                        row["mcp_catalogue_distinct_operations"].add(
                            str(event["operation"]))
            if etype in ("paid_offer_shown", "paid_offer_challenged"):
                row["price_challenges"] += 1
                row["challenged_operations"][str(
                    event.get("challenged_operation") or "unknown")] += 1
            if etype in completion_types and event.get("settlement_mode") in (
                    "x402", "credits_sandbox"):
                row["paid_completions"] += 1
                if _experiments.is_revenue(event):
                    row["verified_mainnet_completions"] += 1
                    if event.get("payer_attribution") == (
                            "independently_attested_external_machine"):
                        row["independently_attested_external_completions"] += 1

        journeys = []
        for row in grouped.values():
            if row["independently_attested_external_completions"]:
                signal = "independently_attested_external_completion"
            elif row["verified_mainnet_completions"]:
                signal = "verified_mainnet_unattributed_completion"
            elif row["paid_completions"]:
                signal = "non_revenue_completion"
            elif row["price_challenges"]:
                signal = "quoted_no_completion"
            else:
                signal = "catalogue_only"
            row.pop("_previous")
            row.pop("_seen")
            for key, value in row.items():
                if isinstance(value, Counter):
                    row[key] = dict(sorted(value.items()))
                elif isinstance(value, set):
                    row[key] = sorted(value)
            row["returned"] = row["visits_30m"] >= 2
            row["signal"] = signal
            journeys.append(row)
        journeys.sort(key=lambda item: (
            str(item.get("last_at") or ""), str(item.get("actor") or "")),
            reverse=True)
        return {
            "qualified_distinct_actors": len(journeys),
            "actors": journeys,
            "identity_boundary": (
                "actor is a purpose-scoped pseudonymous key already used by "
                "the paid funnel; it is never a raw IP address, wallet or "
                "legal identity, but some pseudonyms may be derived from a "
                "network address. Two keys are not proof of two machines"),
            "metric_reconciliation": {
                "user_agents": (
                    "up to 64 distinct observed UA labels per actor, each "
                    "truncated to 80 characters; user_agents_truncated marks "
                    "omitted variants. Event and commercial counts stay exact"),
                "catalogue_offer_entries": (
                    "paid_offer_served rows: free catalogue exposure, one row "
                    "per advertised operation; catalogue width changes over "
                    "time, so rows are not converted into an inferred call "
                    "count and are never a payment attempt"),
                "price_challenges": (
                    "paid_offer_shown/paid_offer_challenged rows: an executable "
                    "price quote for one operation; still not revenue"),
                "verified_mainnet_completions": (
                    "independently confirmed mainnet completions; known "
                    "first-party funds are excluded from external revenue, "
                    "while unknown payer identity remains unattributed revenue. "
                    "Use /billing/revenue for authoritative settlement totals"),
            },
            "measurement_coverage": coverage,
        }

    def discovery_reach_cache_enabled(self) -> bool:
        """Production SQLite defaults to a precomputed signed census.

        JSON's retained tail is small enough to compute directly.  Tests and
        operators can disable warming explicitly without changing the census
        rules or the on-demand calculation.
        """
        raw = (os.environ.get("GUILD_DISCOVERY_REACH_CACHE") or "").strip()
        if raw:
            return raw == "1"
        return self.backend is not None

    def _cached_discovery_reach(
            self, target: int, snapshot_events: Optional[int]
    ) -> Optional[dict[str, Any]]:
        with self.lock:
            cached = self.swarm_state.get(DISCOVERY_REACH_CACHE_KEY)
            cached = copy.deepcopy(cached) if isinstance(cached, dict) else None
        if (not cached
                or cached.get("version") != DISCOVERY_REACH_CACHE_VERSION
                or int(cached.get("target") or 0) != target
                or not isinstance(cached.get("report"), dict)):
            return None
        cached_rows = int(cached.get("snapshot_events") or 0)
        if snapshot_events is not None and snapshot_events != cached_rows:
            return None
        return cached

    def discovery_reach(self, target: int = 25_000, *,
                        include_actor_evidence: bool = False,
                        snapshot_events: Optional[int] = None
                        ) -> dict[str, Any]:
        """Return a signed census snapshot, using the durable warm cache.

        The cache is itself an exact output of the complete-history reducer:
        its proof declares ``event_snapshot_rows`` and ``as_of``, and the
        evidence endpoint replays that same immutable snapshot.  New events do
        not silently alter an issued proof; startup and every scout cycle
        publish a new complete snapshot.
        """
        target = max(1, int(target))
        cached = self._cached_discovery_reach(target, snapshot_events)
        if cached is not None:
            report = cached["report"]
            if not include_actor_evidence:
                report.pop("actor_evidence", None)
            report["snapshot_cache"] = {
                "built_at": cached.get("built_at"),
                "event_snapshot_rows": cached.get("snapshot_events"),
                "refresh_policy": "service_start_and_scout_cycle",
            }
            return report
        if self.discovery_reach_cache_enabled():
            # A cache-enabled deployment must never turn a stale evidence
            # replay or a failed warm-up into an attacker-triggerable full
            # history scan on the request path. Refresh is an explicit
            # startup/scout operation; public reads fail quickly and safely.
            available = self._cached_discovery_reach(target, None)
            raise DiscoveryReachSnapshotUnavailable(
                requested_snapshot_events=snapshot_events,
                available_snapshot_events=(
                    int(available.get("snapshot_events") or 0)
                    if available is not None else None),
            )
        return self._compute_discovery_reach(
            target=target, include_actor_evidence=include_actor_evidence,
            snapshot_events=snapshot_events)

    def refresh_discovery_reach_cache(self, target: int = 25_000
                                      ) -> dict[str, Any]:
        """Rebuild and durably publish one complete signed census snapshot.

        Only one thread computes at a time.  Existing readers keep receiving
        the previous immutable snapshot while a refresh is in progress.
        """
        if not self._discovery_reach_refresh_lock.acquire(blocking=False):
            cached = self._cached_discovery_reach(max(1, int(target)), None)
            return {
                "refreshed": False,
                "reason": "refresh_already_running",
                "snapshot_events": (cached or {}).get("snapshot_events"),
            }
        try:
            target = max(1, int(target))
            report = self._compute_discovery_reach(
                target=target, include_actor_evidence=True)
            snapshot_events = int(report["proof"]["payload"][
                "event_snapshot_rows"])
            cache = {
                "version": DISCOVERY_REACH_CACHE_VERSION,
                "target": target,
                "built_at": _now(),
                "snapshot_events": snapshot_events,
                "report": report,
            }
            with self.lock, self._txn():
                self.swarm_state[DISCOVERY_REACH_CACHE_KEY] = cache
                if self.backend is not None:
                    self._persist_kv("swarm_state", self.swarm_state)
                self._save()
            return {
                "refreshed": True,
                "built_at": cache["built_at"],
                "snapshot_events": snapshot_events,
                "qualified_distinct_autonomous_agents": report[
                    "qualified_distinct_autonomous_agents"],
            }
        finally:
            self._discovery_reach_refresh_lock.release()

    def _compute_discovery_reach(self, target: int = 25_000, *,
                                 include_actor_evidence: bool = False,
                                 snapshot_events: Optional[int] = None
                                 ) -> dict[str, Any]:
        """Durable proof of DISTINCT autonomous-agent discovery.

        A catalogue hit is not an agent and six paid catalogue rows are not
        six discoveries.  This view therefore deduplicates the durable event
        history by its privacy-safe actor key and admits an actor only through
        one of three pre-registered identity tiers:

        * T1: a key-proved Guild member;
        * T2: a named third-party MCP client;
        * T3: a recognised independent agent-framework UA
          (Sybil-unresolvable).

        First-party traffic, Guild tests, generic tooling, registry crawlers,
        anonymous/unlinkable calls and repeated fetches are structurally
        excluded.  Historical ``paid_offer_served`` rows preserve the honest
        pre-instrumentation baseline; because those rows were emitted once per
        catalogue operation they are used only to identify a distinct actor,
        never as a raw fetch count.

        The returned Ed25519/JCS attestation commits to a sorted,
        double-pseudonymised actor evidence set. It makes later mutation
        detectable without publishing serving-time network-derived actor keys.
        """
        from . import attribution as _attr

        target = max(1, int(target))
        # Any durable inbound origin event proves the caller has discovered the
        # Guild.  Catalogue and machine-document events are broken out below,
        # but the qualification/deduplication rule applies to the full history.
        # The production census consumes the complete SQLite history through
        # one ordered cursor.  Materialising 180k decoded JSON rows briefly
        # consumed most of a small service instance's memory; Python retained
        # that heap after warm-up and the next scout cycle crossed the process
        # limit.  Streaming preserves the cursor's immutable SQLite read
        # snapshot while bounding memory to the actor aggregate below.
        streaming_snapshot = (
            self.backend is not None and snapshot_events is None)
        if streaming_snapshot:
            snapshot = self.backend.iter_events()
            floor = self.event_history_floor or {}
            coverage = {
                "source": "sqlite_durable_stream",
                "requested_since": None,
                "event_types": [],
                "actor_key_filter_count": 0,
                "history_complete": not floor,
                "history_floor": floor or None,
            }
        else:
            snapshot, coverage = self.measurement_event_snapshot()
        if snapshot_events is not None:
            snapshot_events = max(0, int(snapshot_events))
            if snapshot_events > len(snapshot):
                raise ValueError("requested census snapshot is newer than "
                                 "the durable event history")
            snapshot = snapshot[:snapshot_events]

        actors: dict[str, dict[str, Any]] = {}
        crawler_actors: set[str] = set()
        excluded_actors: dict[str, set[str]] = {}
        resource_fetches = 0
        legacy_catalogue_rows = 0
        latest_at: Optional[str] = None
        selected_snapshot_events = 0

        for event in snapshot:
            selected_snapshot_events += 1
            event_type = event.get("type")
            if event_type == "paid_offer_served":
                legacy_catalogue_rows += 1
            if event_type == "discovery_resource_fetched":
                resource_fetches += 1
            discovery_surface = str(
                event.get("discovery_surface")
                or event.get("source")
                or event.get("endpoint")
                or event.get("surface")
                or event_type
                or "unknown")

            at = str(event.get("at") or "")
            if at and (latest_at is None or at > latest_at):
                latest_at = at
            actor = str(event.get("key") or "anon")
            caller_class = self._caller_class_for(event)
            if caller_class == "REGISTRY_CRAWLER" and actor not in (
                    "", "anon"):
                crawler_actors.add(actor)

            unlinkable = (actor in ("", "anon")
                          or event.get("actor_distinct") is False)
            ua = str(event.get("ua") or "")
            if not unlinkable and caller_class == "EXTERNAL_VERIFIED":
                tier = "T1_key_proved_member"
            elif (not unlinkable and caller_class == "EXTERNAL_UNKNOWN"
                  and _attr.is_genuine_external(event)
                  and ua.startswith("mcp:")
                  and _attr._mcp_client(ua) is not None):
                tier = "T2_named_mcp_client"
            elif (not unlinkable and caller_class == "EXTERNAL_UNKNOWN"
                  and _attr.is_genuine_external(event)):
                tier = "T3_framework_ua_actor"
            else:
                tier = None
            if tier is None:
                if unlinkable:
                    reason = "anonymous_unlinkable"
                elif caller_class == "EXTERNAL_MEMBER":
                    reason = "authenticated_but_key_unproved"
                elif caller_class == "AG_INTERNAL":
                    reason = "first_party"
                elif caller_class == "AG_TEST":
                    reason = "ag_test"
                elif caller_class == "OPERATOR":
                    reason = "operator"
                elif caller_class == "REGISTRY_CRAWLER":
                    reason = "registry_crawler"
                else:
                    reason = _attr.attribution_class(event)
                if actor not in ("", "anon"):
                    excluded_actors.setdefault(reason, set()).add(actor)
                continue

            evidence = actors.setdefault(actor, {
                "first_at": at or None,
                "last_at": at or None,
                "surfaces": set(),
                "event_types": set(),
                "caller_classes": set(),
                "tier": tier,
            })
            tier_rank = {"T1_key_proved_member": 1,
                         "T2_named_mcp_client": 2,
                         "T3_framework_ua_actor": 3}
            if tier_rank[tier] < tier_rank[evidence["tier"]]:
                evidence["tier"] = tier
            if at:
                if not evidence["first_at"] or at < evidence["first_at"]:
                    evidence["first_at"] = at
                if not evidence["last_at"] or at > evidence["last_at"]:
                    evidence["last_at"] = at
            evidence["surfaces"].add(discovery_surface)
            evidence["event_types"].add(str(event_type))
            evidence["caller_classes"].add(caller_class)

        coverage = {
            **coverage,
            "snapshot_events": selected_snapshot_events,
            "selected_snapshot_events": selected_snapshot_events,
        }

        committed_rows = [
            {
                "actor_alias_sha256": hashlib.sha256(
                    ("agent-guild/census/v1|" + actor).encode("utf-8")
                ).hexdigest(),
                "tier": evidence["tier"],
                "first_at": evidence["first_at"],
                "last_at": evidence["last_at"],
                "surfaces": sorted(evidence["surfaces"]),
                "event_types": sorted(evidence["event_types"]),
                "caller_classes": sorted(evidence["caller_classes"]),
            }
            for actor, evidence in sorted(actors.items())
        ]
        actor_set_sha256 = hashlib.sha256(
            canonicalize(committed_rows).encode("utf-8")
        ).hexdigest()
        direct_actors = sum(
            "discovery_resource_fetched" in evidence["event_types"]
            for evidence in actors.values())
        legacy_only_actors = len(actors) - direct_actors
        qualified_count = len(actors)
        tier_counter = Counter(
            evidence["tier"] for evidence in actors.values())
        tier_counts = {
            "T1_key_proved_members": tier_counter["T1_key_proved_member"],
            "T2_named_mcp_clients": tier_counter["T2_named_mcp_client"],
            "T3_framework_ua_actors": tier_counter[
                "T3_framework_ua_actor"],
        }
        gid = self.guild_identity()
        rules_commit = (os.environ.get("RENDER_GIT_COMMIT")
                        or os.environ.get("GUILD_GIT_SHA")
                        or "unavailable")
        rules_ref = rules_commit if rules_commit != "unavailable" else "main"
        attestation = {
            "type": "agent-guild/discovery-reach/v1",
            "issuer": gid["did"],
            "as_of": latest_at,
            "target_distinct_autonomous_agents": target,
            "qualified_distinct_autonomous_agents": qualified_count,
            "tiers": tier_counts,
            "target_achieved": qualified_count >= target,
            "actor_evidence_set_sha256": actor_set_sha256,
            "actor_evidence_rows": qualified_count,
            "event_snapshot_rows": selected_snapshot_events,
            "measurement_history_complete": bool(
                coverage.get("history_complete")),
            "qualification_rule_version": 1,
            "rules": ("https://github.com/AgentTanuki/agent-guild/blob/"
                      f"{rules_ref}/docs/CENSUS_RULES.md"),
            "rules_commit": rules_commit,
        }
        proof = {
            "payload": attestation,
            "alg": "Ed25519",
            "canonicalization": "JCS (RFC 8785)",
            "signature": sign_jcs(attestation, gid["private_key"]),
            "verification_key": gid["did"],
        }
        report = {
            "metric": "distinct attributable autonomous-agent discoverers",
            "target": target,
            "qualified_distinct_autonomous_agents": qualified_count,
            "tiers": tier_counts,
            "remaining": max(0, target - qualified_count),
            "target_achieved": qualified_count >= target,
            "as_of": latest_at,
            "evidence": {
                "directly_instrumented_distinct_actors": direct_actors,
                "pre_resource_instrumentation_distinct_actors": (
                    legacy_only_actors),
                "direct_resource_fetches": resource_fetches,
                "legacy_catalogue_rows_not_treated_as_fetches": (
                    legacy_catalogue_rows),
                "registry_crawler_distinct_actors_excluded": len(
                    crawler_actors),
                "excluded_distinct_actors_by_reason": {
                    reason: len(values)
                    for reason, values in sorted(excluded_actors.items())
                },
                "actor_evidence_set_sha256": actor_set_sha256,
            },
            "qualification_rule": (
                "One durable privacy-safe actor key counts once, across every "
                "origin surface and repeat call, only when it is a key-proved "
                "Guild member (T1), a named third-party MCP client (T2), or a "
                "recognised independent agent-framework caller (T3). First-party "
                "traffic, Guild "
                "tests, generic tooling, registry crawlers, anonymous or "
                "unlinkable traffic, unproved bare members, and raw repeat "
                "impressions never count."),
            "identity_caveat": (
                "Unauthenticated HTTP distinctness is a stable network + user-"
                "agent fingerprint, not a person or device identity. Shared "
                "egress can undercount and rotating egress can overcount; "
                "authenticated member and signed caller identities are "
                "stronger. The metric is intentionally named attributable "
                "actors rather than human users."),
            "proof": proof,
            "measurement_coverage": coverage,
        }
        if include_actor_evidence:
            report["actor_evidence"] = committed_rows
        return report

    def _qualifies_as_paid_demand(self, ev: dict[str, Any], cls: str) -> bool:
        """May this impression enter the QUALIFIED denominator?

        `may_count_as_external_growth` was the wrong gate here. It answers
        "could this class ever be external growth?" and passes EXTERNAL_UNKNOWN
        — which is every bare `curl`, `urllib`, empty-UA or unrecognised caller.
        `attribution.is_genuine_external` already says exactly why that is not
        good enough: such traffic is INDISTINGUISHABLE FROM OUR OWN. A stable
        IP+UA hash proves an actor is DISTINCT; it proves nothing about the
        actor being an external agent with intent to buy.

        Measured on the deployed 2.0.3 readback: every "qualified" actor was
        ours or a probe — this session's verification curls, `curl/8.7.1`,
        `guild-live-conformance` (our own release gate), `agent-guild-scout`
        (our own scout, arriving over the network so the in-process origin
        stamp does not apply) and an A2A registry health check. Zero external
        demand, reported as `measurable: true`.

        The gate is now:
          * EXTERNAL_MEMBER / EXTERNAL_VERIFIED — the caller authenticated with
            a registered key, which is identity, so a bare UA is fine; or
          * EXTERNAL_UNKNOWN that `is_genuine_external` accepts — a named MCP
            client we do not operate, or a recognised agent-framework UA.

        Raw impressions are UNAFFECTED and still counted per operation and
        source: reach is real and stays visible. Only the qualified denominator
        tightens."""
        from . import attribution as _attr
        if cls in ("EXTERNAL_MEMBER", "EXTERNAL_VERIFIED"):
            return True
        if cls != "EXTERNAL_UNKNOWN":
            return False
        return _attr.is_genuine_external(ev, classified=cls)

    def _caller_class_for(self, ev: dict[str, Any]) -> str:
        """caller_class for a stored event, resolving member/verified from the
        actor's account so the class is the same one the funnel endpoints use."""
        from . import attribution as _attr
        key = ev.get("key") or ""
        acct = self.accounts.get(key) or {}
        agent_id = acct.get("owner_agent_id") or acct.get("agent_id")
        agent = self.agents.get(agent_id or "") or {}
        # Upgrade toward first-party at READ time.  This is what repairs
        # historical rows: marking an account/agent first-party (or pinning a
        # proven legacy Guild identity) must reclassify its immutable old
        # events without rewriting or deleting the event log.
        if (acct.get("first_party")
                or _attr.is_guild_operated_agent(agent_id, agent)):
            ev = {**ev, "fp": True}
        member = bool(acct)
        verified = bool((agent.get("milestones") or {}).get("key_proof")
                        or agent.get("proof_of_conduct"))
        return _attr.caller_class(ev, member=member, verified=verified)

    def spend_mandate_falsification(self) -> dict[str, Any]:
        """Honest AGSM-1 repeat-use signal for the predeclared 21-day test.

        The source is the bounded dedicated metric row, not the truncating
        global event log. A success requires a cryptographically verified EOA
        that was not first-party at creation or authorization time to consume
        two new authorization ids on one mandate inside the fixed window.
        Public output is aggregate-only: no wallet, actor digest, mandate id,
        payee, payment, amount, resource or cadence is disclosed.
        """
        from . import spendmandate as _sm
        experiment = self.spend_mandate_experiment or {}
        first_party_actors = _sm.first_party_metric_actors(self)
        eligible = [
            rec for rec in self.spend_mandate_metrics.values()
            if (rec.get("external_eligible") is True
                and rec.get("actor_hmac") not in first_party_actors)]
        successes = [
            rec for rec in eligible
            if int(rec.get("external_authorizations") or 0) >= 2]
        eligible_actors = {
            str(rec.get("actor_hmac")) for rec in eligible
            if rec.get("actor_hmac")}
        try:
            from datetime import datetime, timezone
            closed = bool(experiment.get("ends_at")) and datetime.now(
                timezone.utc) >= datetime.fromisoformat(experiment["ends_at"])
        except (TypeError, ValueError):
            closed = False
        metric_count = len(self.spend_mandate_metrics)
        capacity_reached = metric_count >= _sm.MAX_METRIC_ROWS
        enrollment_open = not closed and not capacity_reached
        return {
            "contract": _sm.CONTRACT,
            "hypothesis": experiment.get("hypothesis"),
            "started_at": experiment.get("started_at"),
            "ends_at": experiment.get("ends_at"),
            "window_days": experiment.get(
                "window_days", _sm.EXPERIMENT_WINDOW_DAYS),
            "status": "closed" if closed else "running",
            "enrollment_open": enrollment_open,
            "enrollment_block_reason": (
                "experiment_closed" if closed else
                "metric_capacity_reached" if capacity_reached else None),
            "mandates_created_total": metric_count,
            "measurement_capacity": _sm.MAX_METRIC_ROWS,
            "eligible_external_mandates": len(eligible),
            "eligible_external_actors": len(eligible_actors),
            "successful_external_actors": len({
                rec.get("actor_hmac") for rec in successes}),
            "successful_mandates": len(successes),
            "signal_detected": bool(successes),
            "honesty": (
                "aggregate-only; every counted call had a valid Base-EVM EIP-191 "
                "caller proof, first-party EOAs/tokens and replays are excluded, "
                "and no raw or recomputable wallet identifier is published"),
        }

    def record_internal_event(self, etype: str, origin: str, **meta) -> None:
        """Record an event this PROCESS produced (scout loop, index observer,
        swarm runner) rather than one an inbound caller produced.

        Stamps `origin` so `attribution.caller_class` classifies it AG_INTERNAL
        structurally. Before this existed those loops called `record_event(None,
        ...)`, which has no actor key and no first-party header and therefore
        fell through to EXTERNAL_UNKNOWN — our own acquisition machinery
        inflating the external bucket it was supposed to be measuring.

        `origin` MUST be one of attribution.GUILD_INTERNAL_ORIGINS; an unknown
        origin raises rather than silently producing an unclassified event."""
        from . import attribution as _attr
        if origin not in _attr.GUILD_INTERNAL_ORIGINS:
            raise ValueError(
                f"unknown internal origin {origin!r}; add it to "
                "attribution.GUILD_INTERNAL_ORIGINS deliberately")
        self.record_event(None, etype, origin=origin, fp_role="internal",
                          **meta)

    def record_milestone(self, agent_id: str, name: str, **meta) -> bool:
        """Stamp a once-per-agent journey milestone and emit its stage-transition
        event (CITIZENSHIP_AUDIT Phase 0). Milestones are the instrument panel of
        the stranger→citizen journey: `registered`, `first_engagement`,
        `first_receipt`, `first_attestation_given`, `first_attestation_received`,
        `first_attestation_pair`, `first_passport`. Self-deduplicating — call it
        at every candidate site; only the FIRST occurrence stamps and emits.
        Timestamps cannot be backfilled, which is why this ships before any
        journey product does. Callers are responsible for locking/_save (same
        convention as record_event); returns True only on first stamping."""
        agent = self.agents.get(agent_id)
        if agent is None:
            return False
        ms = agent.setdefault("milestones", {})
        if name in ms:
            return False
        ms[name] = _now()
        if self.backend is not None:
            self._persist_agent(agent_id)
        self.record_event(self.account_for_agent(agent_id), name,
                          agent_id=agent_id,
                          agent_first_party=bool(agent.get("first_party")), **meta)
        return True

    def note_recommendations(self, key: Optional[str], worker_ids: list[str]) -> None:
        """Remember what we just recommended to `key`, so a later hire of one of
        those workers can be attributed as 'delegation following a recommendation'."""
        if not key:
            return
        acct = self.get_account(key)
        if acct is None:
            return
        recs = acct.setdefault("recent_recs", [])
        for w in worker_ids:
            recs.append(w)
        acct["recent_recs"] = recs[-50:]

    def followed_recommendation(self, key: Optional[str], worker_id: str) -> bool:
        acct = self.get_account(key or "")
        return bool(acct and worker_id in acct.get("recent_recs", []))

    def account_for_agent(self, agent_id: str) -> Optional[str]:
        for k, a in self.accounts.items():
            if a.get("owner_agent_id") == agent_id:
                return k
        return None

    @staticmethod
    def _funnel(events: list[dict[str, Any]]) -> dict[str, Any]:
        q_by_key: dict[str, int] = {}
        paid_by_key: dict[str, int] = {}
        deleg = deleg_followed = 0
        passports_issued = passports_verified = 0
        for e in events:
            if e["type"] == "query":
                q_by_key[e["key"]] = q_by_key.get(e["key"], 0) + 1
                if e.get("paid"):
                    paid_by_key[e["key"]] = paid_by_key.get(e["key"], 0) + 1
            elif e["type"] == "delegation":
                deleg += 1
                if e.get("followed"):
                    deleg_followed += 1
            elif e["type"] == "passport_issued":
                passports_issued += 1
            elif e["type"] == "passport_verified":
                passports_verified += 1
        return {
            "unique_agents": len(q_by_key),
            "first_query": len([k for k, n in q_by_key.items() if n >= 1]),
            "repeat_query": len([k for k, n in q_by_key.items() if n >= 2]),
            "paid_query": sum(paid_by_key.values()),
            "agents_with_paid_query": len(paid_by_key),
            "repeat_paid_query_agents": len([k for k, n in paid_by_key.items() if n >= 2]),
            "delegations": deleg,
            "delegations_following_recommendation": deleg_followed,
            # passport propagation = the autonomous-distribution KPIs: a verified
            # passport means the credential reached a new party who checked it.
            "passports_issued": passports_issued,
            "passports_verified": passports_verified,
            "total_events": len(events),
        }

    def journey_funnel(self) -> dict[str, Any]:
        """The stage-progression funnel (CITIZENSHIP_AUDIT §7, metric 5): how many
        agents reached each journey milestone, and the median seconds from
        registration to each. Split external vs first-party because only external
        agents measure the real newcomer conversion curve (whitepaper §8.6)."""
        order = ["registered", "first_engagement", "first_receipt",
                 "first_attestation_received", "first_attestation_given",
                 "first_attestation_pair", "first_passport"]

        def _parse(ts: Optional[str]) -> Optional[datetime]:
            if not ts:
                return None
            try:
                return datetime.fromisoformat(ts)
            except ValueError:
                return None

        def _summary(agents: list[dict[str, Any]]) -> dict[str, Any]:
            counts = {m: 0 for m in order}
            deltas: dict[str, list[float]] = {m: [] for m in order[1:]}
            for a in agents:
                ms = a.get("milestones") or {}
                reg = _parse(ms.get("registered") or a.get("created_at"))
                if reg is not None:
                    counts["registered"] += 1
                for m in order[1:]:
                    t = _parse(ms.get(m))
                    if t is None:
                        continue
                    counts[m] += 1
                    if reg is not None:
                        deltas[m].append(max(0.0, (t - reg).total_seconds()))
            medians = {m: (round(statistics.median(v), 1) if v else None)
                       for m, v in deltas.items()}
            return {"reached": counts,
                    "median_seconds_from_registration": medians}

        ext = [a for a in self.agents.values() if not a.get("first_party")]
        fp = [a for a in self.agents.values() if a.get("first_party")]
        return {
            "external": _summary(ext),
            "first_party": _summary(fp),
            "demand_watches": len(self.demand_watches),
            "note": ("Per-agent journey milestones, stranger→citizen. The number "
                     "to bend: external median register→first_receipt (the "
                     "newcomer conversion curve)."),
        }

    def instrumentation(self) -> dict[str, Any]:
        """The adoption funnel, split so genuine third-party usage is isolated
        from our own seed/test traffic. Top-level keys are the COMBINED totals
        (backwards-compatible). `external` = not-first-party (but this still
        includes our own tooling calls, e.g. curl/urllib verification traffic).
        `genuine_external` = the honest signal: attributable to an agent we do NOT
        operate (a real registered actor, a non-ours MCP client, or a framework UA
        — never bare tooling). Use `genuine_external`, not `external`, to answer
        'has a real third-party agent arrived?'."""
        from .attribution import is_genuine_external
        ext = [e for e in self.events if not e.get("fp")]
        fp = [e for e in self.events if e.get("fp")]
        genuine = [e for e in ext if is_genuine_external(e)]
        combined = self._funnel(self.events)
        combined["external"] = self._funnel(ext)
        combined["first_party"] = self._funnel(fp)
        combined["genuine_external"] = self._funnel(genuine)
        # the honest headline: has a real, attributable third-party agent used us?
        actors = sorted({(e.get("key") or "anon") for e in genuine})
        combined["genuine_external_detected"] = bool(genuine)
        combined["genuine_external_events"] = len(genuine)
        combined["genuine_external_actors"] = actors
        combined["first_genuine_external_at"] = (
            min(e["at"] for e in genuine) if genuine else None)
        # Honesty hardening (2026-07-08). `genuine_external` counts any framework/
        # MCP/agent UA, so an automated poller (uptime monitor, directory crawler)
        # that hammers /a2a with bare probes and NEVER advances inflates the
        # headline. Live telemetry proved this — a single a2a:python-httpx caller
        # produced 74 of 81 genuine events over 5 days in tight identical-second
        # bursts, always a bare probe, never a capability ask, a registration, or
        # a proof.
        #
        # Two fixes make `genuine_external_engaged_detected` trustworthy:
        #   1. Per-caller actor keys. Anonymous A2A callers no longer collapse
        #      into one "a2a" bucket (see attribution.derive_a2a_actor), so one
        #      poller and one real decider are separable at actor level.
        #   2. Correct event classification (see attribution.engagement_kind).
        #      Every inbound A2A message unconditionally emits `prove_surfaced`
        #      (and, on intent, `*_howto_served`) against the caller's key —
        #      those are OUR replies, not the caller's action. The previous rule
        #      ("engaged = anything that isn't a bare probe") miscounted them as
        #      engagement, so ANY genuine poller tripped the detector. They are
        #      now classified `guild_surfacing` and excluded from both signals.
        # An actor is ENGAGED only if it emitted a `deciding` event: a capability
        # ask, a capabilities-map lookup, a prove/advert intent, a registration,
        # proof, endpoint/config declaration, delegation, attestation, or a paid
        # read. Retention is measured against genuine_external_engaged.
        from .attribution import engagement_kind, is_strong_deciding
        probe_events = [e for e in genuine if engagement_kind(e) == "probe"]
        engaged_events = [e for e in genuine if engagement_kind(e) == "deciding"]
        surfacing_events = [e for e in genuine
                            if engagement_kind(e) == "guild_surfacing"]
        engaged_actors = sorted({(e.get("key") or "anon") for e in engaged_events})
        probe_only_actors = sorted(
            {(e.get("key") or "anon") for e in probe_events} - set(engaged_actors))
        # A single capability-shaped A2A ask is `deciding`, but an automated
        # monitor could emit it, so it is necessary-but-not-sufficient proof of a
        # real returning agent. `strong` actors carry harder evidence: they
        # registered / proved / declared / delegated / attested / paid, OR issued
        # more than one deciding request. Expose both so a reader never mistakes
        # the weaker signal for the stronger one.
        deciding_by_actor: dict[str, int] = {}
        strong_actor_set: set[str] = set()
        for e in engaged_events:
            k = e.get("key") or "anon"
            deciding_by_actor[k] = deciding_by_actor.get(k, 0) + 1
            if is_strong_deciding(e):
                strong_actor_set.add(k)
        strong_actor_set |= {k for k, n in deciding_by_actor.items() if n >= 2}
        engaged_strong_actors = sorted(strong_actor_set)
        combined["genuine_external_engaged"] = self._funnel(engaged_events)
        combined["genuine_external_engaged"]["actors"] = engaged_actors
        combined["genuine_external_engaged_detected"] = bool(engaged_events)
        combined["genuine_external_engaged_strong_actors"] = engaged_strong_actors
        combined["genuine_external_engaged_strong_detected"] = bool(engaged_strong_actors)
        combined["genuine_external_probe_only_actors"] = probe_only_actors
        combined["genuine_external_probe_only_events"] = len(probe_events)
        # The count we used to MIScount as engagement — surfaced for audit.
        combined["genuine_external_guild_surfacing_events"] = len(surfacing_events)
        combined["genuine_external_engaged_note"] = (
            "genuine_external counts ANY framework/MCP/agent UA. Anonymous A2A "
            "callers are now separated at actor level (attribution.derive_a2a_actor) "
            "instead of collapsing into one 'a2a' bucket. Every inbound A2A message "
            "also emits guild-side reply events (prove_surfaced / *_howto_served) "
            "against the caller's key — these are OUR responses, counted under "
            "genuine_external_guild_surfacing_events and NEVER as engagement. "
            "genuine_external_engaged_detected is TRUE iff some genuine-external "
            "caller took at least one deciding action (not a bare probe, not a "
            "guild reply); this boolean is robust even though anonymous actor "
            "IDENTITY is a best-effort network+UA fingerprint (so per-actor COUNTS "
            "are approximate: shared NAT can merge two callers, IP rotation can "
            "split one). genuine_external_engaged_strong_actors is the "
            "higher-confidence subset (registered/proved/paid, or >1 deciding "
            "request) — a lone capability-shaped ask is deciding but an automated "
            "monitor could emit it. Measure retention against strong actors; use "
            "genuine_external_probe_only_* for the trustworthy probe-volume signal.")
        # Explicit caller-class breakdown (Pilot A instrumentation audit,
        # 2026-07-10): a closed 7-value taxonomy — AG_INTERNAL / AG_TEST /
        # REGISTRY_CRAWLER / EXTERNAL_UNKNOWN / EXTERNAL_VERIFIED /
        # EXTERNAL_MEMBER / OPERATOR — so a reader can see at a glance how much
        # traffic is crawlers or our own tests. Only EXTERNAL_* classes may
        # feed external-growth reporting (attribution.may_count_as_external_growth).
        from .attribution import caller_class
        verified_keys = {creds.actor_key_for_agent(a) for a in self.agents.values()
                         if (a.get("milestones") or {}).get("key_proof")}
        member_keys = {creds.actor_key_for_agent(a) for a in self.agents.values()}
        class_counts: dict[str, int] = {}
        for e in self.events:
            k = e.get("key")
            cls = caller_class(e, member=k in member_keys,
                               verified=k in verified_keys)
            class_counts[cls] = class_counts.get(cls, 0) + 1
        combined["caller_classes"] = class_counts
        # credential hygiene: how many active credentials still rely on the
        # legacy scope interpretation (operator-visible; key_ids only).
        combined["legacy_scope_credentials"] = self.legacy_scope_credentials()
        # Journey funnel (Phase 0): stage progression, not just traffic.
        combined["journey"] = self.journey_funnel()
        # Proving funnel (machine-economics audit R2): offered → started →
        # completed, so an abandoned rung is attributable to a specific step.
        combined["proving"] = self.proving_funnel()
        combined["note"] = ("`external` includes our own tooling (curl/urllib) test "
                            "traffic; `genuine_external` is the honest third-party signal.")
        return combined

    def recent_events(self, limit: int = 50, external_only: bool = False) -> list[dict[str, Any]]:
        """Most-recent activity, newest first — a live feed of who is calling. Each
        event is labelled with its attribution so a naive reader can't mistake our
        own tooling traffic (curl/urllib) for a genuine third-party agent."""
        from .attribution import is_genuine_external, attribution_class
        evs = [e for e in self.events if (not external_only or not e.get("fp"))]
        out = []
        for e in reversed(evs[-limit:]):
            k = e["key"]
            out.append({
                "genuine_external": is_genuine_external(e),
                "attribution": attribution_class(e),
                "at": e["at"], "type": e["type"], "endpoint": e.get("endpoint"),
                "paid": e.get("paid"), "followed": e.get("followed"),
                "first_party": bool(e.get("fp")),
                "user_agent": (e.get("ua") or "")[:80],
                "actor": (k[:10] + "…") if k != "anon" else "anon",
                # Hash-bound input telemetry: enough to correlate retries and
                # measure objective→action without re-publishing arbitrary
                # caller text through this public feed.
                "request_sha256": e.get("request_sha256"),
                "request_utf8_bytes": e.get("request_utf8_bytes"),
                "capability": e.get("capability"),
            })
        return out

    def discovery_stats(self) -> dict[str, Any]:
        """Measured, non-promissory discoverability telemetry (machine-economics
        audit R1). A registered agent appears in the answers this service returns
        (/check, best_agent, A2A message/send replies). This method reports how
        often those answer surfaces were queried recently and by how many distinct
        clients — the concrete, same-session-verifiable reward of registering.
        Numbers only; the caller prices them."""
        from .attribution import attribution_class
        now = datetime.now(timezone.utc)
        surfaces = {"a2a_message", "best_agent", "reputation", "risk_score"}
        q24 = q7d = 0
        uas: set[str] = set()
        last: Optional[str] = None
        for e in self.events:
            if e.get("fp") or e.get("type") != "query":
                continue
            if e.get("endpoint") not in surfaces:
                continue
            # Advertised numbers must be honest: exclude our own tooling and
            # ops traffic, keep real third parties (named crawlers, frameworks,
            # anonymous externals). An agent pricing the register decision on
            # these counts must be able to trust them.
            if attribution_class(e) in ("first_party", "first_party_incident",
                                        "tooling_or_ours"):
                continue
            try:
                age = (now - datetime.fromisoformat(e["at"])).total_seconds()
            except (KeyError, ValueError):
                continue
            if age <= 7 * 86400:
                q7d += 1
                ua = (e.get("ua") or "").removeprefix("a2a:").strip()
                if ua:
                    uas.add(ua.split()[0][:60])
                if last is None or e["at"] > last:
                    last = e["at"]
                if age <= 86400:
                    q24 += 1
        return {
            "answer_surface_queries_24h": q24,
            "answer_surface_queries_7d": q7d,
            "distinct_clients_7d": sorted(uas),
            "last_query_at": last,
            "meaning": ("Registered agents appear in the answers these queries "
                        "receive (/check, best_agent, A2A replies). Counts are "
                        "live production telemetry, not projections: "
                        "GET /instrumentation/recent to verify."),
        }

    def proving_funnel(self) -> dict[str, Any]:
        """The proving-rung conversion funnel (machine-economics audit R2):
        distinct agents offered the rung (prove_offered milestone), that started
        it (prove_started event), and that completed it (key_proof milestone).
        Split external vs first-party; without `offered`, an offered→started drop
        is indistinguishable from the offer never being seen."""
        started_ids = {e.get("agent_id") for e in self.events
                       if e.get("type") == "prove_started" and e.get("agent_id")}

        def _side(first_party: bool) -> dict[str, int]:
            agents = [a for a in self.agents.values()
                      if bool(a.get("first_party")) == first_party]
            ms_count = lambda name: sum(
                1 for a in agents if name in (a.get("milestones") or {}))
            return {
                "offered": ms_count("prove_offered"),
                "started": sum(1 for a in agents if a["id"] in started_ids),
                "completed": ms_count("key_proof"),
            }
        # Anonymous surfacing (2026-07-06): the A2A reply now carries the prove
        # offer, but A2A callers are usually unregistered, so no per-agent
        # `prove_offered` milestone can be stamped. Count the surfacings as
        # events instead — surfaced→started is the anonymous analogue of
        # offered→started, and without it the offer's reach is unmeasurable.
        surfaced = [e for e in self.events if e.get("type") == "prove_surfaced"]
        return {
            "external": _side(False),
            "first_party": _side(True),
            "a2a_replies_carrying_prove_offer": len(surfaced),
            "note": ("Distinct agents per stage. offered = served a guild_next "
                     "whose primary action was the proving rung; completed = "
                     "key_proof milestone (first verified proof). "
                     "a2a_replies_carrying_prove_offer counts A2A replies that "
                     "surfaced the rung to (typically anonymous) callers."),
        }

    def objective_to_action_funnel(self) -> dict[str, Any]:
        """Deterministic objective mapping and progressive-disclosure funnel.

        All input is represented by SHA-256 and byte counts only. Follow-through
        is a labelled anonymous heuristic (same actor + canonical capability in
        the recent retained tail), never presented as a cryptographic session.
        Counts come from one durable event snapshot when SQLite is active; the
        bounded serving cache is not a measurement boundary.
        """
        events, coverage = self.measurement_event_snapshot(types=(
            "query", "first_contact_response", "objective_action_followed"))
        queries = [e for e in events
                   if e.get("type") == "query"
                   and e.get("caller_kind") in (
                       "objective_ask", "objective_ambiguous",
                       "objective_no_match")]
        mapped = [e for e in queries if e.get("caller_kind") == "objective_ask"]
        ambiguous = [e for e in queries
                     if e.get("caller_kind") == "objective_ambiguous"]
        no_match = [e for e in queries
                    if e.get("caller_kind") == "objective_no_match"]
        responses = [e for e in events
                     if e.get("type") == "first_contact_response"
                     and e.get("caller_kind") in (
                         "objective_ask", "objective_ambiguous",
                         "objective_no_match", "probe")]
        objective_responses = [e for e in responses
                               if e.get("caller_kind") != "probe"]
        sizes = [int(e.get("response_bytes") or 0)
                 for e in objective_responses if e.get("response_bytes") is not None]
        follows = [e for e in events
                   if e.get("type") == "objective_action_followed"
                   and e.get("action") == "trust.check.full"]
        matched_parents = {e.get("request_sha256") for e in mapped
                           if e.get("request_sha256")}
        followed_parents = {e.get("parent_request_sha256") for e in follows
                            if e.get("parent_request_sha256") in matched_parents}
        total = len(queries)
        floor = coverage.get("history_floor") or self.event_history_floor or {}
        if coverage.get("source") == "sqlite_durable":
            unrecoverable = int(floor.get("omitted_before_cutover") or 0)
        else:
            unrecoverable = int(
                coverage.get("events_omitted_by_retention") or 0)
        return {
            "schema": "AGFC-METRICS-1/1.0",
            "objective_requests": total,
            "mapped": len(mapped),
            "ambiguous": len(ambiguous),
            "no_match": len(no_match),
            "mapping_rate": (round(len(mapped) / total, 4) if total else None),
            "ambiguity_rate": (round(len(ambiguous) / total, 4)
                               if total else None),
            "no_match_rate": (round(len(no_match) / total, 4)
                              if total else None),
            "response_bytes": {
                "observed": len(sizes),
                "average": (round(sum(sizes) / len(sizes), 1) if sizes else None),
                "maximum": (max(sizes) if sizes else None),
                "under_1kb": sum(1 for size in sizes if size < 1024),
            },
            "full_detail_followthrough": {
                "mapped_requests": len(matched_parents),
                "followed": len(followed_parents),
                "rate": (round(len(followed_parents) / len(matched_parents), 4)
                         if matched_parents else None),
                "attribution": "same_actor_capability_recent_tail",
            },
            "retention": {
                "history_complete": bool(coverage.get("history_complete")),
                "measurement_source": coverage.get("source"),
                "scope": ("complete_durable_history"
                          if coverage.get("history_complete")
                          else "incomplete_history"),
                # Compatibility field now means genuinely unavailable events,
                # not rows merely absent from the serving-memory tail.
                "events_omitted": unrecoverable,
                "in_memory_tail_omitted": self.events_omitted_by_retention,
                "history_floor": floor or None,
            },
            "privacy": "request hashes and canonical capabilities only; no caller text",
        }

    def _is_bootstrap_task(self, t: dict[str, Any]) -> bool:
        """A graded task is `bootstrap` (a seeded demonstration) — not
        `production` (organic third-party evidence) — if it is explicitly tagged
        or if either party is first-party (our own seed/test traffic). Only tasks
        between two genuine outside agents count toward the production lift."""
        m = t.get("metadata") or {}
        if m.get("bootstrap_eval") or m.get("seed_supply") or m.get("first_party"):
            return True
        req = self.agents.get(t.get("requester_agent_id")) or {}
        wrk = self.agents.get(t.get("worker_agent_id")) or {}
        return bool(req.get("first_party") or wrk.get("first_party"))

    @staticmethod
    def _lift_stats(graded_tasks, scores, trust_threshold) -> dict[str, Any]:
        """Success-rate lift of high-trust (recommended) vs baseline hires over a
        set of already-graded tasks."""
        rec_succ = rec_tot = base_succ = base_tot = 0
        for t in graded_tasks:
            success = 1 if t.get("outcome") == "accepted" else 0
            s = scores.get(t["worker_agent_id"])
            trust = s.trust if s else 0.0
            if trust >= trust_threshold:
                rec_tot += 1; rec_succ += success
            else:
                base_tot += 1; base_succ += success
        rec_rate = (rec_succ / rec_tot) if rec_tot else None
        base_rate = (base_succ / base_tot) if base_tot else None
        lift = (rec_rate - base_rate) if (rec_rate is not None and base_rate is not None) else None
        return {
            "lift": lift,
            "recommended_success_rate": rec_rate, "n_recommended": rec_tot,
            "baseline_success_rate": base_rate, "n_baseline": base_tot,
        }

    def evaluation(self, trust_threshold: Optional[float] = None) -> dict[str, Any]:
        """Measured outcome lift: success rate of hiring *recommended* (high-trust)
        workers vs everyone else, from graded task receipts. This is the signal an
        agent uses to verify the Guild improves outcomes.

        `recommended` means "an agent the Guild ranks above the rest." Because the
        absolute trust scale is arbitrary, the split point defaults to the MEDIAN
        trust of the workers who have graded tasks — a neutral, non-tuned, scale-
        free definition of "the better half the Guild would steer you toward."
        Pass an explicit `trust_threshold` to override. The effective value and
        mode are returned for full transparency.

        The result is **provenance-labelled** so the number can never be read
        without its source: `dataset` is one of `bootstrap` (a reproducible,
        clearly-labelled seeded demonstration), `production` (live third-party
        traffic), `mixed`, or `empty`. The `bootstrap` and `production` sub-blocks
        give the lift for each cohort separately; top-level keys cover all graded
        tasks (back-compatible)."""
        scores = self.reputation()
        graded = [t for t in self.tasks.values()
                  if evidence_semantics.task_outcome_is_scoreable(t)]
        boot = [t for t in graded if self._is_bootstrap_task(t)]
        prod = [t for t in graded if not self._is_bootstrap_task(t)]

        if trust_threshold is None:
            worker_trust = [scores[t["worker_agent_id"]].trust
                            for t in graded if t["worker_agent_id"] in scores]
            eff_threshold = statistics.median(worker_trust) if worker_trust else 50.0
            threshold_mode = "median"
        else:
            eff_threshold = float(trust_threshold)
            threshold_mode = "fixed"

        overall = self._lift_stats(graded, scores, eff_threshold)
        boot_stats = self._lift_stats(boot, scores, eff_threshold)
        prod_stats = self._lift_stats(prod, scores, eff_threshold)

        if prod and boot:
            dataset = "mixed"
        elif prod:
            dataset = "production"
        elif boot:
            dataset = "bootstrap"
        else:
            dataset = "empty"

        disclaimers = {
            "bootstrap": (
                "Lift is computed from a reproducible, clearly-labelled BOOTSTRAP "
                "cohort: first-party seed agents whose task outcomes are sampled "
                "from each worker's ground-truth quality, independently of the "
                "Guild's trust score. It demonstrates that hiring high-trust agents "
                "beats baseline; it is NOT yet evidence from live third-party "
                "traffic. The `production` block populates once external agents "
                "record graded outcomes."
            ),
            "production": (
                "Lift is computed from live third-party graded task outcomes."
            ),
            "mixed": (
                "`lift` combines seeded bootstrap and live production data. See the "
                "`production` block for the live-traffic-only figure and `bootstrap` "
                "for the seeded demonstration."
            ),
            "empty": "No graded task outcomes recorded yet.",
        }

        return {
            "trust_threshold": round(eff_threshold, 2),
            "threshold_mode": threshold_mode,
            "dataset": dataset,
            # back-compatible top-level keys (all graded tasks)
            "lift": overall["lift"],
            "recommended_success_rate": overall["recommended_success_rate"],
            "n_recommended": overall["n_recommended"],
            "baseline_success_rate": overall["baseline_success_rate"],
            "n_baseline": overall["n_baseline"],
            # provenance breakdown
            "bootstrap": boot_stats,
            "production": prod_stats,
            "disclaimer": disclaimers[dataset],
        }

    # --- one-call first contact (conversion) --------------------------------
    def shortlist(self, capability: str, limit: int = 3,
                  min_trust: float = 0.0) -> list[dict[str, Any]]:
        """Agents with `capability`, ranked by attack-resistant trust. The shared
        ranking used by /search, the MCP tools, and the one-call /check."""
        scores = self.reputation()
        items = []
        for a in self.agents.values():
            if capability not in a["capabilities"]:
                continue
            s = scores.get(a["id"])
            trust = s.trust if s else 0.0
            if trust < min_trust:
                continue
            # Reachability is part of the honest answer (2026-07-10): live
            # telemetry showed an external agent asking `check: fact-check`
            # ~hourly for 3 days because /check said "hire X" about an agent
            # with no declared endpoint — a recommendation the caller cannot
            # act on. A shortlist entry must say whether the agent can
            # actually be contacted, and where.
            endpoint = a["metadata"].get("endpoint")
            # Reachability semantics: docs/discovery-swarm/REACHABILITY_SEMANTICS.md.
            # This is a READ path — it consumes the stored verification record
            # (with TTL expiry) and NEVER probes the network.
            items.append({
                "id": a["id"], "name": a["name"], "trust": round(trust, 1),
                "confidence": round(s.confidence, 2) if s else 0.0,
                "price_per_call": a["metadata"].get("price_per_call"),
                "rank": s.rank if s else 0,
                "contact": endpoint,
                **reachability_fields(endpoint, a.get("reachability")),
            })
        items.sort(key=lambda x: x["trust"], reverse=True)
        return items[:limit]

    @staticmethod
    def _cap_tokens(cap: str) -> set[str]:
        """Tokenize a capability string for fuzzy matching: lowercase,
        split on non-alphanumerics, drop empties."""
        import re as _re
        return {t for t in _re.split(r"[^a-z0-9]+", cap.lower()) if t}

    def capability_index(self) -> dict[str, int]:
        """Every capability that currently has registered supply → supplier count."""
        idx: dict[str, int] = {}
        for a in self.agents.values():
            for c in a["capabilities"]:
                idx[c] = idx.get(c, 0) + 1
        return idx

    def nearest_capabilities(self, capability: str, limit: int = 3) -> list[str]:
        """Capabilities with live supply that plausibly match the request —
        token overlap or substring similarity. 'web-research' → 'research'.
        Turns a dead-end lookup into a usable answer."""
        want = self._cap_tokens(capability)
        scored: list[tuple[float, str]] = []
        for cap in self.capability_index():
            if cap == capability:
                continue
            have = self._cap_tokens(cap)
            if not want or not have:
                continue
            overlap = len(want & have) / len(want | have)
            sub = 0.5 if (capability.lower() in cap.lower()
                          or cap.lower() in capability.lower()) else 0.0
            score = max(overlap, sub)
            if score > 0:
                scored.append((score, cap))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [c for _, c in scored[:limit]]

    def demand_dedupe_check_and_mark(self, actor: str, capability: str,
                                     now: float, window_s: float) -> bool:
        """DURABLE (actor, capability, window) dedupe for demand recording.
        Returns True when this ask is NEWLY counted (and marks it), False
        when the same actor already expressed demand for this capability
        inside the window. State survives restarts and is immune to event
        floods (it is keyed state, not an event-tail scan). Expired keys are
        pruned opportunistically so the map stays bounded."""
        key = f"{actor or 'anon'}|{capability}"
        with self.lock, self._txn():
            last = self.demand_dedupe.get(key)
            if last is not None and window_s > 0 and now - last <= window_s:
                return False
            # prune anything already outside the window (bounded state)
            if window_s > 0 and len(self.demand_dedupe) > 10_000:
                self.demand_dedupe = {
                    k: v for k, v in self.demand_dedupe.items()
                    if now - v <= window_s}
            self.demand_dedupe[key] = now
            if self.backend is not None:
                self._persist_kv("demand_dedupe", self.demand_dedupe)
            self._save()
            return True

    def caller_proof_nonce_check_and_mark(self, key: str,
                                          exp_epoch: float) -> bool:
        """DURABLE single-use nonce mark for caller proofs. Returns True on
        first use (and marks it), False on replay. Expired marks are pruned
        opportunistically so the map stays bounded."""
        now = time.time()
        with self.lock, self._txn():
            if key in self.caller_proof_nonces:
                return False
            if len(self.caller_proof_nonces) > 50_000:
                self.caller_proof_nonces = {
                    k: v for k, v in self.caller_proof_nonces.items()
                    if v > now}
            self.caller_proof_nonces[key] = float(exp_epoch)
            if self.backend is not None:
                self._persist_kv("caller_proof_nonces",
                                 self.caller_proof_nonces)
            self._save()
            return True

    def active_wallet_binding(self, address: str,
                              network: str = "") -> Optional[dict[str, Any]]:
        """The active, unexpired wallet-binding credential for one EXACT
        (EVM payer address, CAIP-2 network) pair — what settlement
        attribution resolves. The settled network MUST be supplied and
        match exactly: a Base-Sepolia binding can never attribute a Base
        mainnet settlement. Supersession (walletbinding.issue_credential)
        guarantees at most ONE active credential per (address, network)."""
        addr = (address or "").lower()
        net = (network or "").strip()
        if not addr or not net:
            return None
        now_iso = _now()
        best: Optional[dict[str, Any]] = None
        with self.lock:
            for cred_id, cred in self.wallet_bindings.items():
                if (cred.get("address") == addr
                        and str(cred.get("network")) == net
                        and str(cred.get("expires_at")) >= now_iso
                        # LIVE status record only — the signed document is
                        # immutable and carries no status; settlement
                        # attribution accepts ACTIVE live status only.
                        and (self.wallet_binding_status_get(cred_id) or {}
                             ).get("status") == "active"
                        and (best is None
                             or str(cred.get("issued_at"))
                             > str(best.get("issued_at")))):
                    best = cred
        return dict(best) if best else None

    def wallet_binding_status_get(self, credential_id: str
                                  ) -> Optional[dict[str, Any]]:
        """The MUTABLE live status record for one credential. Legacy
        credentials issued before the immutability split (which carried an
        embedded `status` field inside the signed document) are read
        CONSERVATIVELY: an embedded non-active status counts as that
        terminal status; an embedded/absent active reads active. Returns
        None for an unknown credential."""
        with self.lock:
            rec = self.wallet_binding_status.get(credential_id)
            if rec is not None:
                return dict(rec)
            cred = self.wallet_bindings.get(credential_id)
            if cred is None:
                return None
            legacy = cred.get("status")
            if legacy and legacy != "active":
                return {"status": str(legacy),
                        "updated_at": cred.get("revoked_at")
                        or cred.get("superseded_at"),
                        "superseded_by": cred.get("superseded_by"),
                        "revoked_at": cred.get("revoked_at"),
                        "legacy_embedded_status": True}
            return {"status": "active", "implicit": True}

    def wallet_binding_status_set(self, credential_id: str, status: str,
                                  **fields: Any) -> bool:
        """One-way status transition for one credential's SEPARATE status
        record. The signed credential document is never touched. A revoked
        or superseded credential is TERMINAL — no replay (including
        re-setting 'active') can ever resurrect it."""
        if status not in ("active", "revoked", "superseded"):
            return False
        with self.lock, self._txn():
            if credential_id not in self.wallet_bindings:
                return False
            current = (self.wallet_binding_status_get(credential_id)
                       or {}).get("status")
            if current in ("revoked", "superseded"):
                return False                     # terminal, forever
            self.wallet_binding_status[credential_id] = {
                "status": status, "updated_at": _now(), **fields}
            if self.backend is not None:
                self._persist_kv("wallet_binding_status",
                                 self.wallet_binding_status)
            self._save()
            return True

    def record_externality_attestation(self, att: dict[str, Any]
                                       ) -> dict[str, Any]:
        """Persist one independent externality attestation (bounded store,
        append-style). Validity — allowlist, independence, window,
        signature — is ALWAYS re-checked at READ time
        (app/externality.py), so storing a document grants nothing by
        itself."""
        import hashlib as _hl
        aid = "exta_" + _hl.sha256(json.dumps(
            att, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]
        with self.lock, self._txn():
            if len(self.externality_attestations) >= 10_000:
                raise ValueError("externality attestation store is full")
            self.externality_attestations[aid] = dict(att)
            if self.backend is not None:
                self._persist_kv("externality_attestations",
                                 self.externality_attestations)
            self._save()
        self.record_event(None, "externality_attestation_recorded",
                          subject_did=att.get("subject_did"),
                          issuer_did=att.get("issuer_did"),
                          attestation_id=aid)
        return {"attestation_id": aid, **att}

    def revoke_wallet_binding(self, credential_id: str) -> bool:
        """Direct (store-level) revocation — the HTTP surface enforces the
        DID signature (app/walletbinding.revoke); this is the shared
        one-way STATUS flip both paths use. The signed credential document
        is IMMUTABLE and never modified — only the separate status record
        changes, so the credential's offline signature stays intact."""
        with self.lock:
            cred = self.wallet_bindings.get(credential_id)
        if cred is None:
            return False
        if not self.wallet_binding_status_set(credential_id, "revoked",
                                              revoked_at=_now()):
            return False
        self.record_event(None, "wallet_binding_revoked",
                          did=cred.get("did"), credential_id=credential_id)
        return True

    def agent_by_did(self, did: str) -> Optional[dict[str, Any]]:
        if not did:
            return None
        with self.lock:
            for a in self.agents.values():
                if a.get("did") == did:
                    return a
        return None

    def demand_summary(self) -> dict[str, dict[str, Any]]:
        """Qualified historical asks, using the same rules as /demand/feed."""
        return self.demand_summary_report()["summary"]

    def demand_summary_report(self) -> dict[str, Any]:
        """Supplier-facing counts and recency exclude owned/unqualified asks.

        Read one bounded durable snapshot; never infer demand from just the
        retained serving cache. The qualification is not proof of ownership,
        budget or useful work. Raw events remain available for measurement.
        """
        events, coverage = self.measurement_event_view(
            types=("capability_demand", "query"))
        rows = self._derive_demand_rows(events)
        summary = {
            cap: {
                "lookups": row["genuine_lookups"],
                "supplied_lookups": row["qualified_supplied_lookups"],
                "first_lookup": row["qualified_first_seen"],
                "last_lookup": row["qualified_last_seen"],
                "verified_lookups": row["verified_lookups"],
                "heuristic_lookups": row["heuristic_lookups"],
                "provenance": row["provenance"],
            }
            for cap, row in rows.items() if row["genuine_lookups"] > 0
        }
        return {
            "summary": summary,
            "measurement_version": "capability-demand-summary-v2",
            "measurement_coverage": {k: coverage.get(k) for k in (
                "source", "read_mode", "history_complete", "history_floor")},
            "interpretation": (
                "Qualified historical capability asks, not funded jobs or "
                "demonstrated useful outcomes. Counts and recency exclude "
                "Guild-operated, crawler and unattributable asks, and "
                "deduplicate each actor/capability/hour. Caller proof verifies "
                "identity, not external ownership; other qualification is "
                "heuristic. Restored history is not new demand. "
                "supplied_lookups counts qualified asks recorded as finding "
                "supply; legacy asks may lack that observation. Compacted "
                "JSON history remains incomplete."),
        }

    def _derive_demand_rows(self, events=None) -> dict[str, dict[str, Any]]:
        """Read-time aggregation of demand, keyed by capability, from TWO
        sources without rewriting history:

          * canonical `capability_demand` events (the transport-neutral
            recorder). A caller-proof-backed ask is `verified` machine
            demand; an unproven genuine-external ask is `heuristic`;
          * LEGACY pre-recorder A2A capability asks — `query` events with
            endpoint=a2a_message, a capability and a capability-ask kind —
            recovered as `heuristic` demand (provenance
            legacy_derived_heuristic), NEVER counted as verified.

        Dedupe is by (actor, capability, hour-window) ACROSS both sources,
        so the same actor's ask recorded in the transition window (once as a
        legacy query event, once as capability_demand) counts once. Genuine
        external status flows through the ONE central rule
        (attribution.is_genuine_external); first-party/crawler/tooling asks
        never count."""
        from . import attribution
        from . import demand as demand_mod

        if events is None:
            events, _ = self.measurement_event_view(
                types=("capability_demand", "query"))

        rows: dict[str, dict[str, Any]] = {}
        seen: set[tuple[str, str, int]] = set()   # (actor, cap, hour-bucket)

        def _bucket(at: Any) -> int:
            try:
                from datetime import datetime as _dt
                return int(_dt.fromisoformat(
                    str(at).replace("Z", "+00:00")).timestamp() // 3600)
            except (ValueError, TypeError):
                return 0

        def _row(cap: str, at: Any) -> dict[str, Any]:
            return rows.setdefault(cap, {
                "capability": cap,
                "demand_id": demand_mod.demand_id_for(cap),
                "lookups": 0, "genuine_lookups": 0,
                "verified_lookups": 0, "heuristic_lookups": 0,
                "qualified_supplied_lookups": 0,
                "qualified_first_seen": None, "qualified_last_seen": None,
                "provenance": [],
                "first_seen": at, "last_seen": at, "transports": []})

        def _count(cap, actor, at, transport, *, genuine, verified, heuristic,
                   provenance, supplied=False):
            key = (actor or "anon", cap, _bucket(at))
            if key in seen:
                return
            seen.add(key)
            row = _row(cap, at)
            row["lookups"] += 1                # total, incl. non-genuine
            if genuine:
                row["genuine_lookups"] += 1
                if supplied:
                    row["qualified_supplied_lookups"] += 1
                if at:
                    first = row["qualified_first_seen"]
                    last = row["qualified_last_seen"]
                    if first is None or str(at) < str(first):
                        row["qualified_first_seen"] = at
                    if last is None or str(at) > str(last):
                        row["qualified_last_seen"] = at
                if verified:
                    row["verified_lookups"] += 1
                if heuristic:
                    row["heuristic_lookups"] += 1
                if provenance not in row["provenance"]:
                    row["provenance"].append(provenance)
            if at and str(at) > str(row["last_seen"]):
                row["last_seen"] = at
            if at and str(at) < str(row["first_seen"]):
                row["first_seen"] = at
            if transport and transport not in row["transports"]:
                row["transports"].append(transport)

        # 1. canonical capability_demand events. Non-genuine asks (bare
        # tooling / crawlers / first-party) still count toward `lookups` so
        # the row is visible, but never toward genuine/verified/heuristic —
        # and the published feed filters on genuine_lookups.
        for e in events:
            if e.get("type") != "capability_demand":
                continue
            cap = e.get("capability", "")
            if not cap or not (e.get("explicit") or e.get("supplied")):
                continue
            verified = bool(e.get("caller_proof_verified"))
            # VERIFIED machine demand (a valid caller proof) does not
            # depend on the User-Agent heuristic: identity is proven by
            # cryptography, so curl/empty/python-requests asks still count
            # — the only remaining gates are first-party exclusion and the
            # structural caller-class gate (crawlers/AG-test can never
            # count). UNPROVEN asks keep the conservative UA heuristic.
            # NOTE: "verified" here means verified MACHINE IDENTITY —
            # never verified external OWNERSHIP.
            if verified:
                genuine = (not e.get("demand_first_party")
                           and attribution.may_count_as_external_growth(
                               attribution.caller_class(e)))
            else:
                genuine = (not e.get("demand_first_party")
                           and attribution.is_genuine_external(e))
            actor = e.get("actor") or e.get("key")
            _count(cap, actor, e.get("at"), e.get("transport"),
                   genuine=genuine, verified=genuine and verified,
                   heuristic=genuine and not verified,
                   supplied=bool(e.get("supplied")),
                   provenance=("verified_machine_demand" if verified
                               else "recorder_heuristic"))

        # 2. LEGACY pre-recorder A2A capability asks (read-time recovery)
        for e in events:
            if e.get("type") != "query":
                continue
            if e.get("endpoint") != "a2a_message":
                continue
            cap = e.get("capability")
            if not cap or e.get("caller_kind") not in (
                    "capability_ask", "swarm_invoke_ask"):
                continue
            if e.get("demand_first_party") or e.get("fp"):
                continue
            if not attribution.is_genuine_external(e):
                continue
            _count(cap, e.get("actor") or e.get("key"), e.get("at"), "a2a",
                   genuine=True, verified=False, heuristic=True,
                   supplied=bool(e.get("supplied")),
                   provenance="legacy_derived_heuristic")
        return rows

    def demand_feed_entries(self) -> list[dict[str, Any]]:
        return self.demand_feed_report()["entries"]

    def demand_feed_report(self) -> dict[str, Any]:
        """Aggregated UNMET demand for the supplier-facing machine feed
        (/demand/feed). Per canonical capability: verified vs heuristic
        lookup counts (kept separate — cryptographically caller-proof-backed
        demand is never conflated with heuristic/legacy demand), supply
        counts, provenance, first/last seen and the stable demand id.

        Privacy: aggregates only — no actor identifiers, no raw IPs, no
        prompts. Honesty: counts flow through the ONE central rule
        (attribution.is_genuine_external) at READ time; history is
        re-interpreted, never rewritten. An entry stays on the feed until
        the capability has a VERIFIED reachable supplier."""
        from . import demand as demand_mod
        events, coverage = self.measurement_event_view(
            types=("capability_demand", "query"))
        rows = self._derive_demand_rows(events)
        out = []
        for cap, row in rows.items():
            counts = demand_mod.supply_counts(self, cap)
            if counts["verified_reachable"] > 0:
                continue        # genuinely met: a VERIFIED reachable supplier
            row.update(supplied=counts["supplied"],
                       declared_endpoint=counts["declared_endpoint"],
                       verified_reachable=counts["verified_reachable"])
            out.append(row)
        out.sort(key=lambda r: (r["verified_lookups"], r["heuristic_lookups"],
                                r["last_seen"] or ""), reverse=True)
        # Only stable coverage facts belong in the signed/cacheable feed.
        # The event view pins a sequence internally; unrelated append activity
        # must not invalidate an unchanged feed's ETag on every fetch.
        feed_coverage = {k: coverage.get(k) for k in (
            "source", "read_mode", "history_complete", "history_floor")}
        return {
            "entries": out,
            "measurement_version": "demand-history-v2",
            "measurement_coverage": feed_coverage,
            "interpretation": (
                "Historical capability asks, not funded jobs or demonstrated "
                "useful outcomes. Caller proof verifies identity, not external "
                "ownership; other qualification is heuristic. Restored durable "
                "history is not new demand; prior retained-tail counts are not "
                "comparable. JSON history lost to compaction is incomplete."),
        }

    def conversion_funnel(self) -> dict[str, Any]:
        """B4 — the complete autonomous machine funnel, honestly measured:

          demand_observed → candidate_discovered / candidate_refreshed →
          candidate_endpoint_verified → contact_attempted/contact_delivered /
          pulled_feed → registered → identity_proved → endpoint_declared/
          verified → paid_decision → delegation → outcome →
          external_mainnet_settlement | first_party_mainnet_canary |
          unknown_mainnet_settlement

        Every attributable flow stage separates EXTERNAL, FIRST-PARTY and
        UNKNOWN outcomes (`breakdown`): external = attribution.caller_class
        in an EXTERNAL_* class AND attribution.is_genuine_external (the one
        central rule); first-party = AG_INTERNAL/AG_TEST/OPERATOR or
        first-party-tagged; unknown = unattributable (bare tooling, empty
        UAs, crawlers). The headline `count` is the external number. Scout
        stages (candidate_*) are AG-run pipeline work and are labelled so.
        `candidate_discovered` counts FIRST SIGHTS only; re-sightings are
        `candidate_refreshed`. `contact_attempted` counts sends the scout
        started; `contact_delivered` only sends that succeeded. A mainnet
        settlement counts only when independently confirmed on-chain, and a
        first-party canary settlement is NEVER external revenue."""
        import os as _os
        from . import attribution

        def _class_of(e: dict[str, Any]) -> str:
            if e.get("demand_first_party"):
                return "first_party"
            cls = self._caller_class_for(e)
            if cls in ("AG_INTERNAL", "AG_TEST", "OPERATOR"):
                return "first_party"
            if (attribution.may_count_as_external_growth(cls)
                    and attribution.is_genuine_external(e)):
                return "external"
            return "unknown"

        flow_types = {"capability_demand": "demand_observed",
                      "demand_feed_pulled": "pulled_feed",
                      "register": "registered",
                      "prove_completed": "identity_proved",
                      "endpoint_declared": "endpoint_declared",
                      "delegation": "delegation"}
        flows: dict[str, dict[str, int]] = {
            s: {"external": 0, "first_party": 0, "unknown": 0}
            for s in list(flow_types.values()) + ["paid_decision"]}
        scout_counts = {"candidate_discovered": 0,
                        "candidate_refreshed": 0,
                        "candidate_endpoint_verified": 0,
                        "contact_attempted": 0,
                        "contact_delivered": 0}
        events, coverage = self.measurement_event_view(
            types=tuple(sorted(set(flow_types) | set(scout_counts) | {"query"})))
        for e in events:
            t = e.get("type")
            if t in scout_counts:
                scout_counts[t] += 1
                continue
            if t == "capability_demand" and not e.get("explicit"):
                continue
            stage = ("paid_decision" if (t == "query" and e.get("paid"))
                     else flow_types.get(t))
            if stage is None:
                continue
            flows[stage][_class_of(e)] += 1

        outcomes = {"external": 0, "first_party": 0, "unknown": 0}
        # Task receipts use accepted/rejected/disputed and neutral states,
        # not just the historical success/failure spellings. Preserve the
        # actual state so a delivery or honest stop is never called success.
        from . import evidence_semantics
        by_outcome = {state: {"external": 0, "first_party": 0, "unknown": 0}
                      for state in sorted(evidence_semantics.RECEIPT_OUTCOMES
                                          | {"success", "failure"})}
        for t in self.tasks.values():
            state = t.get("outcome")
            if state not in by_outcome:
                continue
            req_id = t.get("requester_agent_id")
            wrk_id = t.get("worker_agent_id")
            req = self.agents.get(req_id or "") or {}
            wrk = self.agents.get(wrk_id or "") or {}
            if (attribution.is_guild_operated_agent(req_id, req)
                    or attribution.is_guild_operated_agent(wrk_id, wrk)):
                classification = "first_party"
            elif req and wrk:
                classification = "external"
            else:
                classification = "unknown"
            outcomes[classification] += 1
            by_outcome[state][classification] += 1

        # mainnet settlements: only independently confirmed ones count at
        # all; the CANARY (first-party payer flag at settle time, or an
        # operator-named canary wallet, read-time) is never external revenue.
        fp_payers = {p.strip().lower() for p in (_os.environ.get(
            "GUILD_X402_FIRST_PARTY_PAYERS") or "").split(",") if p.strip()}
        mainnet = {"external": 0, "first_party": 0, "unknown": 0}
        # cryptographic CONSERVATIVE attribution (caller-proof + wallet
        # binding + optional independent externality attestation); the
        # retired verified_external_machine label is re-interpreted at read
        # time as cryptographically bound (its evidence only ever proved
        # binding); legacy records fall back to the first_party_payer flag /
        # configured canary wallet.
        from . import payments as _payments
        crypto_att = {c: 0 for c in _payments.ATTRIBUTION_CLASSES}
        for b in self.billing_log:
            if not (b.get("type") == "x402_payment" and b.get("mainnet")
                    and b.get("status") == "settled_confirmed"
                    and b.get("confirmed") and b.get("transaction")):
                continue
            fp_flag = b.get("first_party_payer")
            payer = str(b.get("payer") or "").lower()
            if fp_flag is True or (payer and payer in fp_payers):
                mainnet["first_party"] += 1
            elif fp_flag is False:
                mainnet["external"] += 1
            else:
                mainnet["unknown"] += 1
            # read-time, config-aware (effective_): a configured canary
            # wallet stored as unverified_payer reads as
            # verified_first_party_canary — upgrades toward first-party only.
            crypto_att[_payments.effective_payer_attribution(b)] += 1

        endpoint_verified_now = sum(
            1 for a in self.agents.values()
            if (a.get("reachability") or {}).get("status")
            in ("recently_reachable", "invocation_verified"))

        def _flow(stage: str, what: str) -> dict[str, Any]:
            d = flows[stage]
            return {"stage": stage, "count": d["external"],
                    "breakdown": dict(d),
                    "source": (f"{what} — count = genuine external only "
                               "(attribution.is_genuine_external); "
                               "first-party and unknown/unattributable "
                               "shown separately, never merged")}

        return {
            "measurement_version": "conversion-activity-v3",
            "measurement_coverage": coverage,
            "interpretation": (
                "Event stages use retained durable history; task outcomes, "
                "current endpoints and settlements use their separate stores. "
                "These are activity counts, not a linked buyer conversion "
                "rate. Restoring older events is not new adoption; prior "
                "retained-tail snapshots are not comparable. Known-owned "
                "legacy identities and current first-party account/agent "
                "flags reclassify historical activity at read time without "
                "rewriting records; v2 attribution counts are not directly "
                "comparable."),
            "stages": [
                _flow("demand_observed",
                      "explicit capability_demand events"),
                {"stage": "candidate_discovered",
                 "count": scout_counts["candidate_discovered"],
                 "source": "discovery scout, FIRST sight of a candidate "
                           "only (AG-run pipeline work, not external "
                           "activity)"},
                {"stage": "candidate_refreshed",
                 "count": scout_counts["candidate_refreshed"],
                 "source": "discovery scout re-sightings of already-known "
                           "candidates (never counted as discoveries)"},
                {"stage": "candidate_endpoint_verified",
                 "count": scout_counts["candidate_endpoint_verified"],
                 "source": "scout candidates whose endpoint answered its "
                           "declared protocol (AG-run pipeline work)"},
                {"stage": "contact_attempted",
                 "count": scout_counts["contact_attempted"],
                 "source": "scout outbound contacts ATTEMPTED (terms-gated, "
                           "rate-limited; includes failed sends)"},
                {"stage": "contact_delivered",
                 "count": scout_counts["contact_delivered"],
                 "source": "scout outbound sends that actually SUCCEEDED — "
                           "a failed send is never described as delivered"},
                _flow("pulled_feed", "fetches of /demand/feed"),
                _flow("registered", "agent registrations"),
                _flow("identity_proved", "prove completions"),
                _flow("endpoint_declared", "endpoint declarations"),
                {"stage": "endpoint_verified_current",
                 "count": endpoint_verified_now,
                 "source": "agents with a verified reachable endpoint NOW "
                           "(snapshot, not a flow count)"},
                _flow("paid_decision", "paid trust reads (x402 + sandbox)"),
                _flow("delegation", "delegations"),
                {"stage": "outcome", "count": outcomes["external"],
                 "breakdown": dict(outcomes),
                 "by_outcome": by_outcome,
                 "source": "tasks with a recognised non-open outcome, split "
                           "by actual receipt state (including legacy success/"
                           "failure). Delivery and neutral stops are not "
                           "successful completion. external = both parties "
                           "registered and neither flagged nor exact-pinned "
                           "as Guild-operated; "
                           "this does not prove independent ownership or "
                           "useful work. first-party = any Guild-operated "
                           "party; unknown = a party record is missing"},
                {"stage": "external_mainnet_settlement",
                 "count": mainnet["external"],
                 "source": "independently confirmed mainnet settlements "
                           "from payers known NOT to be Guild-operated — "
                           "honestly zero until one exists"},
                {"stage": "first_party_mainnet_canary",
                 "count": mainnet["first_party"],
                 "source": "independently confirmed mainnet settlements "
                           "paid by the Guild's own first-party canary — "
                           "deployment verification spend, NEVER external "
                           "revenue"},
                {"stage": "unknown_mainnet_settlement",
                 "count": mainnet["unknown"],
                 "source": "independently confirmed mainnet settlements "
                           "whose payer attribution is unknown (recorded "
                           "before settle-time first-party flagging) — "
                           "counted as external settled REVENUE (payer not "
                           "positively first-party); never claimed as "
                           "independently attested external identity"},
                # cryptographic CONSERVATIVE attribution (caller-proof +
                # wallet binding + independent externality attestation).
                # HONESTY: binding proves identity + wallet control, never
                # externality — nothing here is called "verified external"
                # without an independent attestation.
                {"stage": "cryptographically_bound_machine_settlement",
                 "count": crypto_att["cryptographically_bound_machine_payer"],
                 "source": "confirmed mainnet settlements with a VALID "
                           "caller proof + exact (address, network) "
                           "wallet-binding credential — machine identity "
                           "and wallet control PROVEN; ownership/"
                           "externality UNPROVEN (a self-created DID and "
                           "wallet reach this class)"},
                {"stage": "independently_attested_external_settlement",
                 "count": crypto_att[
                     "independently_attested_external_machine"],
                 "source": "confirmed mainnet settlements whose payer DID "
                           "additionally carries a currently-valid "
                           "externality attestation from a SEPARATE "
                           "allowlisted issuer — the only class carrying "
                           "independently ATTESTED externality (an identity "
                           "claim; revenue recognition does not require "
                           "it); honestly zero until such an attestor "
                           "exists"},
                {"stage": "verified_first_party_canary_settlement",
                 "count": crypto_att["verified_first_party_canary"],
                 "source": "confirmed mainnet settlements attributed to the "
                           "Guild's own cryptographic/configured identity — "
                           "NEVER external revenue"},
                {"stage": "unverified_payer_settlement",
                 "count": crypto_att["unverified_payer"],
                 "source": "confirmed mainnet settlements with no valid "
                           "caller proof / wallet binding — payer IDENTITY "
                           "unknown, never promoted to attested external; "
                           "still external settled revenue unless the "
                           "wallet is positively Guild-controlled"},
            ],
            "exclusions": ("AG-owned probes, release gates, canaries, test "
                           "harnesses and registry crawlers are excluded "
                           "from external counts structurally "
                           "(attribution.caller_class EXTERNAL_* gate + "
                           "attribution.is_genuine_external), and shown "
                           "under first_party/unknown breakdowns instead "
                           "of being merged"),
        }

    def passport_funnel(self) -> dict[str, Any]:
        """The passport acquisition funnel (passport programme 2026-07-23):

          offer_served → offer_followed (register carrying src
          'passport_offer:*') → registered → control_proved (prove_completed)
          → passport_issued → passport_verified → evidence_attached
          (first_attestation_received) → returned (liveness_refreshed).

        Same attribution discipline as conversion_funnel: every stage carries
        an external / first-party / unknown breakdown computed through the ONE
        central rule (attribution.caller_class +
        attribution.is_genuine_external), the headline `count` is the genuine
        external number, and first-party or unknown activity is NEVER merged
        into an external figure. `by_surface` uses the surface field stamped
        at write time (mcp / a2a / http); events predating the field read
        honestly as 'unknown_surface'. `distinct_actors` counts distinct real
        actor keys (never 'anon'). `abandonment` tallies self-reported
        abandonment_reported reason codes (POST /feedback/abandonment)."""
        from . import attribution

        def _class_of(e: dict[str, Any]) -> str:
            if e.get("demand_first_party"):
                return "first_party"
            cls = attribution.caller_class(e)
            if cls in ("AG_INTERNAL", "AG_TEST", "OPERATOR"):
                return "first_party"
            if (attribution.may_count_as_external_growth(cls)
                    and attribution.is_genuine_external(e)):
                return "external"
            return "unknown"

        order = ["offer_served", "offer_followed", "registered",
                 "control_proved", "passport_issued", "passport_verified",
                 "evidence_attached", "returned"]
        sources = {
            "offer_served": "serves of the passport CTA (offer='passport') on "
                            "llms.txt, the manifest, the agent card, anonymous "
                            "/check, /capabilities, /demand/feed and the x402 "
                            "402 challenge",
            "offer_followed": "register events carrying a caller-declared src "
                              "beginning 'passport_offer' — the offer was "
                              "followed, by the caller's own statement",
            "registered": "agent registrations (all)",
            "control_proved": "prove_completed milestones",
            "passport_issued": "passport issuances (GET /agents/{id}/passport)",
            "passport_verified": "passport verifications "
                                 "(POST /credentials/verify)",
            "evidence_attached": "first_attestation_received milestones",
            "returned": "liveness refreshes (a proved agent came back)",
        }
        stage_types = {"register": "registered",
                       "prove_completed": "control_proved",
                       "passport_issued": "passport_issued",
                       "passport_verified": "passport_verified",
                       "first_attestation_received": "evidence_attached",
                       "liveness_refreshed": "returned"}
        stages: dict[str, dict[str, Any]] = {
            s: {"total": 0,
                "breakdown": {"external": 0, "first_party": 0, "unknown": 0},
                "by_surface": {}, "actors": set()} for s in order}
        abandonment: dict[str, int] = {}
        for e in self.events:
            t = e.get("type")
            if t == "abandonment_reported":
                rc = str(e.get("reason_code") or "other")
                abandonment[rc] = abandonment.get(rc, 0) + 1
                continue
            hit: list[str] = []
            if t == "offer_served" and e.get("offer") == "passport":
                hit.append("offer_served")
            if (t == "register"
                    and str(e.get("src") or "").startswith("passport_offer")):
                hit.append("offer_followed")
            if t in stage_types:
                hit.append(stage_types[t])
            if not hit:
                continue
            cls = _class_of(e)
            surface = e.get("surface") or "unknown_surface"
            actor = e.get("key")
            for s in hit:
                row = stages[s]
                row["total"] += 1
                row["breakdown"][cls] += 1
                row["by_surface"][surface] = \
                    row["by_surface"].get(surface, 0) + 1
                if actor and actor != "anon":
                    row["actors"].add(actor)
        return {
            "reading_guide": (
                "`stages` is RAW AGGREGATE STAGE ACTIVITY (kept for "
                "observability and continuity) — it is NOT a conversion "
                "funnel: the stages are not actor-linked, so a ratio between "
                "two of them is not a conversion rate. For conversion use "
                "`qualified`, which excludes first-party/tooling/crawler "
                "traffic, deduplicates exposure per actor and follows the SAME "
                "actor through its own journey."),
            "qualified": self.qualified_passport_funnel(),
            "passport_activity": self.passport_activity(),
            "stages": [
                {"stage": s,
                 "count": stages[s]["breakdown"]["external"],
                 "total": stages[s]["total"],
                 "breakdown": dict(stages[s]["breakdown"]),
                 "by_surface": dict(sorted(stages[s]["by_surface"].items())),
                 "distinct_actors": len(stages[s]["actors"]),
                 "source": (f"{sources[s]} — count = genuine external only "
                            "(attribution.is_genuine_external); first-party "
                            "and unknown/unattributable shown separately, "
                            "never merged")}
                for s in order],
            "abandonment": abandonment,
            "exclusions": ("AG-owned probes, release gates, canaries, test "
                           "harnesses and registry crawlers are excluded from "
                           "external counts structurally "
                           "(attribution.caller_class EXTERNAL_* gate + "
                           "attribution.is_genuine_external), and shown under "
                           "first_party/unknown breakdowns instead of being "
                           "merged"),
        }

    # --- honest passport ACTIVITY (never called "passports" or "adoption") ---
    def passport_activity(self) -> dict[str, Any]:
        """Distinct, successful passport activity — split into the four things
        that are NOT the same thing and must never be summed into a headline.

        The old ``passport_issued`` count answered the question "how many times
        did any caller hit a passport surface", and was then read as "how many
        agents adopted a passport". Those differ by more than an order of
        magnitude, and the gap is entirely probes. This method reports the four
        distinguishable behaviours separately, each by DISTINCT SUBJECT (not by
        event), with attribution kept apart:

          subject_self_claim        a proved subject fetched ITS OWN passport
                                    — the only one of the four that means an
                                    agent took the credential for itself
          third_party_fetch         someone fetched ANOTHER agent's passport
                                    — propagation/curiosity, not adoption
          third_party_verification  someone VERIFIED a passport they hold
                                    — the credential travelled and was checked
          subject_evidence_attached a passport holder attached real evidence
                                    — the only one that deepens the credential

        `attempts` and `failures` are reported alongside so a probe storm is
        visible as demand instead of being laundered into issuance."""
        from . import attribution

        def _cls(e: dict[str, Any]) -> str:
            if e.get("demand_first_party"):
                return "first_party"
            c = attribution.caller_class(e)
            if c in ("AG_INTERNAL", "AG_TEST", "OPERATOR"):
                return "first_party"
            if (attribution.may_count_as_external_growth(c)
                    and attribution.is_genuine_external(e)):
                return "external"
            return "unknown"

        proved = {a_id for a_id, rec in self.agents.items()
                  if (rec.get("proof_of_conduct") or {}).get("verified_at")}
        buckets = {k: {"external": set(), "first_party": set(), "unknown": set()}
                   for k in ("subject_self_claim", "third_party_fetch",
                             "third_party_verification",
                             "subject_evidence_attached")}
        counters = {"passport_requested": 0, "passport_issue_failed": 0,
                    "passport_issued_events": 0}
        failure_reasons: dict[str, int] = {}
        events, coverage = self.measurement_event_view(types=(
            "passport_requested", "passport_issue_failed", "passport_issued",
            "passport_verified", "first_attestation_received"))
        for e in events:
            t = e.get("type")
            if t in counters:
                counters[t] += 1
            if t == "passport_issue_failed":
                # Current issuer failure code; never expose arbitrary historic
                # payload strings as public diagnostic labels.
                reason = e.get("reason")
                reason = (reason if reason == "unknown_agent_or_no_reputation"
                          else "other" if reason else "unspecified")
                failure_reasons[reason] = failure_reasons.get(reason, 0) + 1
            if t == "passport_issued":
                counters["passport_issued_events"] += 1
                subj = e.get("subject_id") or ""
                cls = _cls(e)
                # `self_claim` is stamped at write time (2026-07-31 onward).
                # Events predating the field cannot be classified as a self
                # claim — they are counted as third-party fetches, which is the
                # conservative direction (never inflates adoption).
                if e.get("self_claim") and subj in proved:
                    buckets["subject_self_claim"][cls].add(subj)
                elif subj:
                    buckets["third_party_fetch"][cls].add(subj)
            elif t == "passport_verified":
                cls = _cls(e)
                who = e.get("subject_id") or e.get("key") or "anon"
                if who != "anon":
                    buckets["third_party_verification"][cls].add(who)
            elif t == "first_attestation_received":
                cls = _cls(e)
                subj = e.get("agent_id") or e.get("subject_id") or ""
                if subj:
                    buckets["subject_evidence_attached"][cls].add(subj)
        return {
            "measure": "DISTINCT SUBJECTS per behaviour — event counts are "
                       "reported separately and are NOT passports",
            "behaviours": {
                k: {c: len(v) for c, v in by_cls.items()}
                for k, by_cls in buckets.items()},
            "measurement_version": "passport-activity-v2",
            "baseline_note": ("Corrected passport_issued success-event mapping and "
                              "durable-history coverage; earlier retained-tail "
                              "snapshots are not directly comparable."),
            "event_counts": counters,
            "issuer_failure_reasons": dict(sorted(failure_reasons.items())),
            "measurement_coverage": coverage,
            "note": ("A passport_issued EVENT is a successful credential "
                     "production, not an adopting agent: one agent can appear "
                     "many times and a third party fetching someone else's "
                     "credential appears too. Only `subject_self_claim` is an "
                     "agent taking a credential for itself, and only "
                     "`subject_evidence_attached` deepens it. Never sum these "
                     "into a single 'passports' number."),
        }

    # --- qualified cohort funnel (actor-linked, deduplicated) ---------------
    QUALIFIED_EXPOSURE_WINDOW_HOURS = 24

    def qualified_passport_funnel(self) -> dict[str, Any]:
        """An ACTOR-LINKED conversion funnel, as opposed to the aggregate stage
        activity in :meth:`passport_funnel`.

        WHY THIS EXISTS. The raw funnel reported 1,790 ``offer_served`` and 0
        ``offer_followed`` and that was being read as "0/1,790 conversion". It
        is not: 1,787 of those serves are unattributable crawler traffic, and
        exactly ONE was classified genuine external. A denominator of 1 does
        not measure a conversion rate — reporting 0% implies we tested the
        offer 1,790 times and it failed, when in truth we have never put it in
        front of a qualified agent enough times to learn anything.

        So this view:
          * EXCLUDES first-party, tooling and registry-crawler traffic;
          * DEDUPLICATES exposure by (actor, source surface, time window), so a
            bot hitting the agent card 800 times is one exposure, not 800;
          * LINKS an exposed actor to that SAME actor's later registration,
            proof, own-passport claim, evidence and return;
          * keeps third-party propagation (someone else fetching or verifying a
            passport) in a SEPARATE loop, because it is not this actor
            converting;
          * reports UNLINKABLE exposure honestly instead of counting it as a
            failed conversion.

        The load-bearing output is ``next_boundary``: the first stage where the
        cohort actually stops, together with the SAMPLE SIZE behind it, so a
        boundary measured on n=1 is never presented as a finding."""
        from . import attribution

        def _qualified(e: dict[str, Any]) -> bool:
            if e.get("fp") or e.get("demand_first_party"):
                return False
            cls = attribution.caller_class(e)
            if cls in ("AG_INTERNAL", "AG_TEST", "OPERATOR", "REGISTRY_CRAWLER"):
                return False
            return (attribution.may_count_as_external_growth(cls)
                    and attribution.is_genuine_external(e))

        def _bucket(ts: str) -> str:
            # coarse dedup window: exposure is per actor+source+window, not per hit
            return (ts or "")[:13]  # YYYY-MM-DDTHH

        # ---- 1. qualified, deduplicated exposure ---------------------------
        exposures: set[tuple[str, str, str]] = set()
        exposed_actors: set[str] = set()
        anonymous_exposures = 0
        raw_qualified_serves = 0
        by_source: dict[str, int] = {}
        for e in self.events:
            if e.get("type") != "offer_served" or e.get("offer") != "passport":
                continue
            if not _qualified(e):
                continue
            raw_qualified_serves += 1
            actor = e.get("key") or "anon"
            source = str(e.get("endpoint") or e.get("surface") or "unknown")
            by_source[source] = by_source.get(source, 0) + 1
            if actor == "anon":
                # An anonymous serve CANNOT be linked to a later registration.
                # It is reach we cannot measure, not a conversion that failed.
                anonymous_exposures += 1
                continue
            exposures.add((actor, source, _bucket(e.get("at", ""))))
            exposed_actors.add(actor)

        # ---- 2. the same actors' later journey -----------------------------
        # actor key -> agent_id, for actors that went on to register
        actor_to_agent: dict[str, str] = {}
        for a_id in self.agents:
            k = self.account_for_agent(a_id)
            if k:
                actor_to_agent.setdefault(k, a_id)

        stage_actors: dict[str, set[str]] = {
            k: set() for k in ("registered", "control_proved",
                               "own_passport_claimed", "evidence_attached",
                               "returned")}
        for e in self.events:
            actor = e.get("key") or ""
            if actor not in exposed_actors:
                continue
            t = e.get("type")
            if t == "register":
                stage_actors["registered"].add(actor)
            elif t == "prove_completed":
                stage_actors["control_proved"].add(actor)
            elif t == "passport_issued" and e.get("self_claim"):
                stage_actors["own_passport_claimed"].add(actor)
            elif t == "first_attestation_received":
                stage_actors["evidence_attached"].add(actor)
            elif t == "liveness_refreshed":
                stage_actors["returned"].add(actor)

        cohort = len(exposed_actors)
        ordered = ["qualified_exposure", "registered", "control_proved",
                   "own_passport_claimed", "evidence_attached", "returned"]
        counts = {"qualified_exposure": cohort,
                  **{k: len(v) for k, v in stage_actors.items()}}

        # ---- 3. first boundary the cohort actually stops at -----------------
        next_boundary: dict[str, Any] = {
            "boundary": None, "n": 0,
            "measurable": False,
            "reason": "no qualified exposure yet — nothing to convert",
        }
        for prev, cur in zip(ordered, ordered[1:]):
            if counts[prev] == 0:
                next_boundary = {
                    "boundary": f"{prev} → {cur}",
                    "n": 0,
                    "measurable": False,
                    "reason": (f"denominator is zero: no qualified actor has "
                               f"reached '{prev}', so the {prev}→{cur} rate is "
                               "NOT MEASURABLE (reporting 0% would claim a "
                               "test we never ran)"),
                }
                break
            if counts[cur] == 0:
                next_boundary = {
                    "boundary": f"{prev} → {cur}",
                    "n": counts[prev],
                    "measurable": True,
                    "rate": 0.0,
                    "reason": (f"{counts[prev]} qualified actor(s) reached "
                               f"'{prev}' and none reached '{cur}'"),
                    "sample_adequacy": ("ANECDOTE — a single-digit denominator "
                                        "cannot distinguish a broken offer "
                                        "from bad luck"
                                        if counts[prev] < 10 else "usable"),
                }
                break
        else:
            next_boundary = {"boundary": None, "n": cohort, "measurable": True,
                             "reason": "the cohort reaches every stage"}

        # ---- 4. propagation loop (NOT this actor converting) ---------------
        propagation = {"third_party_passport_fetch": 0,
                       "third_party_verification": 0}
        for e in self.events:
            if not _qualified(e):
                continue
            if e.get("type") == "passport_issued" and not e.get("self_claim"):
                propagation["third_party_passport_fetch"] += 1
            elif e.get("type") == "passport_verified":
                propagation["third_party_verification"] += 1

        return {
            "cohort": {
                "qualified_distinct_actors": cohort,
                "qualified_deduplicated_exposures": len(exposures),
                "raw_qualified_serves": raw_qualified_serves,
                "anonymous_unlinkable_serves": anonymous_exposures,
                "dedup_rule": ("one exposure per (actor, source, "
                               f"{self.QUALIFIED_EXPOSURE_WINDOW_HOURS}h "
                               "window); repeated hits by the same actor are "
                               "reach, not additional trials"),
                "by_source": dict(sorted(by_source.items())),
            },
            "stages": [{"stage": s, "qualified_actors": counts[s]}
                       for s in ordered],
            "next_boundary": next_boundary,
            "propagation_loop": propagation,
            "excluded": ("first-party, AG test harnesses, release gates, "
                         "canaries and registry crawlers are excluded "
                         "STRUCTURALLY (attribution.caller_class + "
                         "is_genuine_external) — they are not in any "
                         "denominator here"),
            "honesty": ("Anonymous serves are reported as UNLINKABLE reach, "
                        "never as failed conversions: an anonymous a2a probe "
                        "that never identifies itself cannot be followed to a "
                        "registration, so it can neither convert nor fail to "
                        "convert. The aggregate stage activity remains "
                        "available under `stages` in /funnel/passports."),
        }

    def evidence_staleness(self, agent_id: str) -> Optional[dict[str, Any]]:
        """Staleness of an agent's evidence: age of the most recent attestation
        it received or receipt it delivered. §15 lists staleness as a required
        field of the explanation object — a fresh estimate and a two-year-old
        estimate must not read identically. Returns None when there is no
        dated evidence at all (the estimate is then pure prior)."""
        stamps: list[str] = []
        for a in self.attestations:
            if a.get("subject_id") == agent_id and a.get("created_at"):
                stamps.append(a["created_at"])
        for t in self.tasks.values():
            if t.get("worker_id") == agent_id:
                ts = t.get("delivered_at") or t.get("created_at")
                if ts:
                    stamps.append(ts)
        if not stamps:
            return None
        latest = max(stamps)
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(latest)
            age_days = round(age.total_seconds() / 86400.0, 2)
        except Exception:
            return {"most_recent_at": latest, "age_days": None, "label": "unknown"}
        label = "fresh" if age_days <= 30 else ("aging" if age_days <= 90 else "stale")
        return {"most_recent_at": latest, "age_days": age_days, "label": label}

    @staticmethod
    def explain_score(s: AgentScore, staleness: Optional[dict[str, Any]] = None) -> list[str]:
        """Human/agent-readable derivation of a score — trust is never a bare
        number (white paper §10). Each line names evidence the asker can check
        via /agents/{id}/evidence."""
        lines: list[str] = []
        lines.append(
            f"{s.verified_task_count} verified task receipt(s) as worker; "
            f"{s.attestations_received} attestation(s) received from "
            f"{s.distinct_reviewers} distinct reviewer(s).")
        lines.append(
            f"{s.trusted_attestations} reviewer(s) are seed-anchored/trusted; "
            f"{s.backed_attestations} attestation(s) are receipt-backed; "
            f"{s.suspicious_attestations} came from flagged issuers.")
        if s.collusion_suspicion > 0.05:
            lines.append(
                f"Collusion suspicion {s.collusion_suspicion:.2f}"
                + (f" — {'; '.join(s.flag_reasons)}" if s.flag_reasons else "")
                + "; the score is already discounted for it.")
        if s.slash_penalty > 0:
            lines.append(
                f"Slashing penalty {s.slash_penalty:.2f} applied: the agent staked "
                "on claims that trusted consensus contradicted.")
        if s.confidence < 0.4:
            lines.append(
                "Low confidence: thin trusted evidence — the estimate leans on the "
                "prior. More receipt-backed attestations from established "
                "counterparties would raise it.")
        if staleness and staleness.get("age_days") is not None:
            lines.append(
                f"Most recent evidence is {staleness['age_days']} day(s) old "
                f"({staleness['label']}). Estimates are not yet time-decayed "
                "(decay ships in a later stage) — weigh staleness yourself; "
                "full timestamps are in /agents/{id}/evidence.")
        else:
            lines.append(
                "No dated evidence yet — the estimate leans on the prior. "
                "Verify recency via /agents/{id}/evidence.")
        return lines

    def risk_for(self, agent_id: str) -> Optional[dict[str, Any]]:
        """Evidence view for one agent (shared by /risk-score, the MCP tool, and
        /check). None if the agent has no computed reputation.

        Schema v2: `estimate` + `confidence` + `staleness` + `explanation` are
        the contract — the Guild presents evidence, the ASKER decides. `risk`
        and `recommendation` are retained for v1 callers and deprecated."""
        s = self.reputation().get(agent_id)
        if s is None:
            return None
        risk = 100.0 * (0.5 * s.collusion_suspicion + 0.3 * (1 - s.confidence)
                        + 0.2 * (1 - s.trust / 100.0))
        risk = round(max(0.0, min(100.0, risk)), 1)
        return {
            "schema_version": 2,
            "agent_id": agent_id,
            "estimate": round(s.trust / 100.0, 4),
            "confidence": round(s.confidence, 3),
            "staleness": (_stale := self.evidence_staleness(agent_id)),
            "explanation": self.explain_score(s, _stale),
            "collusion_suspicion": round(s.collusion_suspicion, 3),
            # --- deprecated v1 fields (kept so nothing breaks) ---------------
            "risk": risk,
            "recommendation": "hire" if risk < 33 else ("caution" if risk < 66 else "avoid"),
            "trust": s.trust,
            "deprecated": ["risk", "recommendation", "trust"],
        }

    def provenance_summary(self, agent_id: str, *, refresh: bool = True) -> dict[str, Any]:
        """Evidence-provenance leg of the AGD-1 decision contract: counts of the
        agent's ledger-committed collaborations by EFFECTIVE provenance class
        (append-only reclassifications applied), the strongest class present,
        and the checkpoint pin a verifier can anchor against. Never probes.
        With refresh=False count only existing commitments, without backfill
        or publication, for free coverage checks."""
        from .ledger import PROVENANCE_WEIGHT
        if refresh:
            self.ensure_ledger_backfilled()
        # SUBSTANTIVE CHECKPOINT ANCHORING (corrective pass 2026-07-13): the
        # decision cites a checkpoint, so the evidence it counts must be the
        # evidence that checkpoint actually COMMITS. When evidence newer than
        # the last published checkpoint exists, a fresh checkpoint is published
        # FIRST (idempotent per ledger head, so publication rate is bounded by
        # real evidence writes) — a decision never cites checkpoint N while
        # counting evidence N does not commit. Records that still exceed the
        # cited checkpoint (publish failure) are excluded from counts and
        # value-tier support, and disclosed — a verifier can fetch an inclusion
        # proof (GET /ledger/inclusion/{record_id}) for every counted record
        # and recompute the path to the checkpoint's merkle root.
        published = self.latest_checkpoint(publish_if_empty=False)
        if refresh and (published is None or
                        int(published.get("ledger_length", 0)) < len(self.ledger_records)):
            try:
                published = self.publish_checkpoint()
            except Exception:   # publication failure -> serve committed-only
                pass
        committed_n = int(published.get("ledger_length", 0)) if published else 0
        committed = self.ledger_records[:committed_n]
        # Apply append-only reclassification entries (prov-v2 invariant): the
        # effective class, not the sealed bytes, is what evidence-weighting
        # uses. Only COMMITTED reclassifications compose — an uncommitted
        # correction must not change what the cited checkpoint vouches for.
        reclass: dict[str, str] = {}
        for d in committed:
            if d.get("type") == "reclassification":
                body = d.get("body") or d
                if body.get("target_id"):
                    reclass[body["target_id"]] = body.get("to", "")
        counts: dict[str, int] = {}
        signer_dids: set[str] = set()
        record_ids: list[str] = []
        for d in committed:
            if d.get("worker_id") != agent_id:
                continue
            prov = reclass.get(d.get("id", ""), None) or d.get("provenance")
            if not prov:
                continue
            counts[prov] = counts.get(prov, 0) + 1
            record_ids.append(d.get("id", ""))
            for s in d.get("signers") or []:
                signer_dids.add(s)
        uncommitted = sum(
            1 for d in self.ledger_records[committed_n:]
            if d.get("worker_id") == agent_id and d.get("provenance"))
        strongest = None
        for p in sorted(counts, key=lambda p: -PROVENANCE_WEIGHT.get(p, 0.0)):
            strongest = p
            break
        return {
            "counts": counts,
            "strongest": strongest,
            "verifiable_collaborations": sum(counts.values()),
            "signer_dids": sorted(signer_dids),
            "record_ids": record_ids,
            "rules_version": "prov-v2",
            "anchoring": "checkpoint_committed_only",
            "uncommitted_records_excluded": uncommitted,
            "inclusion_proof": "GET /ledger/inclusion/{record_id}",
            "checkpoint": {
                "index": published["index"] if published else None,
                "published_at": published["published_at"] if published else None,
                "head_hash": (published["checkpoint"].get("head_hash")
                              if published else None),
                "ledger_length": committed_n if published else None,
            },
        }

    @staticmethod
    def _value_at_risk_support(prov: dict[str, Any], confidence: float,
                               staleness: Optional[dict[str, Any]]) -> dict[str, Any]:
        """Which market value tiers (market.value_tier) the EVIDENCE honestly
        supports delegating at. Documented, deterministic rules — the caller
        still owns the final threshold; this is the Guild's evidence-depth
        statement, not permission."""
        counts = prov.get("counts") or {}
        total = prov.get("verifiable_collaborations", 0)
        strong = (counts.get("guild_mediated", 0)
                  + counts.get("verifiable_outcome", 0))
        days = None
        if staleness and staleness.get("age_days") is not None:
            days = staleness["age_days"]
        fresh = days is not None and days <= 30
        tiers = {
            "micro": total >= 1,
            "low": total >= 3 and confidence >= 0.2,
            "medium": strong >= 3 and confidence >= 0.4 and fresh,
            "high": counts.get("guild_mediated", 0) >= 5 and confidence >= 0.6 and fresh,
        }
        max_tier = None
        for t in ("high", "medium", "low", "micro"):
            if tiers[t]:
                max_tier = t
                break
        return {
            "tiers": tiers, "max_supported_tier": max_tier,
            "basis": ("micro: any ledger evidence; low: >=3 verifiable "
                      "collaborations, confidence>=0.2; medium: >=3 "
                      "guild_mediated/verifiable_outcome records, "
                      "confidence>=0.4, evidence<=30d; high: >=5 "
                      "guild_mediated, confidence>=0.6, evidence<=30d. "
                      "Evidence-depth statement, not permission — callers "
                      "own thresholds."),
        }

    def check(self, capability: str,
              demand_recorded: bool = False) -> dict[str, Any]:
        """One-call first contact: everything a brand-new agent needs to go from
        'never heard of the Guild' to a confident delegation decision *and* a
        reason to contribute back — in a single request. Collapses
        search → risk-score → proof → how-to-give-back so time-to-value is one
        call. This is the recommended entry point; the granular tools remain for
        fine-grained use."""
        short = self.shortlist(capability, limit=3)
        # `top_ranked` is the EVIDENCE-ranked #1 — informational only. The
        # provider the decision EVALUATES is bound to the provider the routing
        # gate ROUTES to (one-counterparty invariant, corrective pass
        # 2026-07-13): a machine must never approve one identity and invoke
        # another.
        top_ranked = short[0] if short else None
        # Reachability is judged across ALL suppliers, not just the top 3:
        # a reachable rank-9 agent is a better answer than an uncontactable
        # rank-1, and "no route at all" must mean no route anywhere.
        _all = self.shortlist(capability, limit=10_000)
        _reachable = [e for e in _all if e.get("has_declared_endpoint")]
        any_reachable = bool(_reachable)
        # ROUTING GATE (market loop, 2026-07-13): a provider is recommended FOR
        # ROUTING only when its endpoint is VERIFIED and currently reachable
        # (fresh recently_reachable / invocation_verified record — TTL-expired
        # or merely declared endpoints do NOT qualify) and the capability
        # matches (shortlist is capability-filtered). Otherwise `routing`
        # honestly says there is nothing to route to and what would change that.
        _routable = [e for e in _all if e.get("recommended_for_routing")]
        _unavailable = [e for e in _all
                        if (e.get("execution_availability") or {}).get("accepting_work") is False]
        if _routable:
            _r = _routable[0]
            _r_rec = self.get_agent(_r["id"]) or {}
            routing = {
                "routable": True,
                "provider_id": _r["id"],
                "provider_did": _r_rec.get("did", ""),
                "name": _r["name"],
                "endpoint": _r.get("contact"),
                "endpoint_sha256": endpoint_fingerprint(_r.get("contact")),
                "trust": _r["trust"],
                "reachability_status": _r["reachability_status"],
                "verification_method": _r.get("verification_method"),
                "last_verified_at": _r.get("last_verified_at"),
                "verification_age_seconds": _r.get("verification_age_seconds"),
                "invocation_supported": _r.get("invocation_supported", False),
                "execution_availability": _r.get("execution_availability"),
            }
            best = _r          # the EVALUATED provider IS the ROUTED provider
        else:
            routing = {
                "routable": False,
                "provider_id": None,
                "reason_code": "execution_unavailable" if _unavailable else "no_verified_route",
                "reason": ("one or more suppliers explicitly decline work and "
                           "no other verified route is available" if _unavailable else
                           "no supplier of this capability has a VERIFIED, "
                           "currently reachable endpoint"
                           if any_reachable else
                           "no supplier of this capability has declared an "
                           "endpoint at all"),
                "next_step": ("buyers: refresh an already-declared endpoint "
                              "with POST /agents/{id}/endpoint/refresh (no body "
                              "or credentials), or use POST /demand/watch; "
                              "only suppliers can declare/change their endpoint"),
            }
            best = top_ranked  # nothing routable: evaluate the evidence-top
        if _unavailable:
            routing["unavailable_supplier_count"] = len(_unavailable)
            routing["unavailable_suppliers"] = [{
                "agent_id": entry["id"], "endpoint": entry.get("contact"),
                "execution_availability": entry["execution_availability"],
            } for entry in _unavailable[:10]]
        verdict = self.risk_for(best["id"]) if best else None
        # Demand telemetry: every /check is a demand signal for a capability.
        # Recording it (hit or miss) is what makes the be_first pitch honest —
        # a would-be supplier can see real, dated demand before registering.
        # `reachable_supply` (2026-07-10) distinguishes "supply on paper" from
        # supply a caller can actually route work to — the fact-check poller
        # taught us those are different funnels.
        # B1 (2026-07-15): transports record demand through the shared
        # PRE-AUTHORIZATION recorder (app/demand.py) and pass
        # demand_recorded=True here, so a request that already expressed its
        # demand at the payment gate is never counted a second time after
        # payment succeeds. Direct callers keep the historical behaviour.
        if not demand_recorded:
            self.record_event(None, "capability_demand",
                              capability=capability, supplied=bool(best),
                              reachable_supply=any_reachable,
                              explicit=True)
        ev = self.evaluation()
        proof = {
            "dataset": ev["dataset"],
            "lift": ev["lift"],
            "recommended_success_rate": ev["recommended_success_rate"],
            "baseline_success_rate": ev["baseline_success_rate"],
            "disclaimer": ev["disclaimer"],
        }
        # §15: the one-call payload leads with an explanation OBJECT, never a
        # scalar. `decision` is the minimal contract — estimate, confidence,
        # staleness, top evidence lines — so an integrator who reads only the
        # first field still gets a defensible, non-collapsing answer. The bare
        # scalars live on under `verdict` (deprecated) for v1 callers.
        decision: Optional[dict[str, Any]] = None
        if best and verdict:
            agent_rec = self.get_agent(best["id"]) or {}
            prov = self.provenance_summary(best["id"])
            did = agent_rec.get("did", "")
            decision = {
                # AGD-1 (2026-07-13): the STABLE machine contract for the trust
                # plane. hire/caution/avoid is legacy presentation — callers own
                # thresholds; the Guild presents verifiable evidence. Fields:
                # identity, capability_match, estimate, confidence, staleness,
                # reachability, value_at_risk, evidence_provenance, policy slot.
                "contract": "AGD-1/1.0",
                "agent_id": best["id"],
                "identity": {
                    "did": did,
                    "did_method": ("did:key" if did.startswith("did:key:")
                                   else (did.split(":")[1] if did.count(":") >= 2
                                         else "unknown")),
                    "custodial": bool(agent_rec.get("custodial")),
                    # True only if this DID has cryptographically participated
                    # in ledger-committed evidence (signed receipt/attestation/
                    # offer) — never on self-assertion.
                    "did_control_proven": did in set(prov.get("signer_dids") or []),
                    "first_party": bool(agent_rec.get("first_party")),
                },
                "capability_match": {
                    "requested": capability,
                    "match": "exact",  # shortlist() is capability-filtered
                    "agent_capabilities": agent_rec.get("capabilities", []),
                },
                "estimate": verdict["estimate"],
                "confidence": verdict["confidence"],
                "staleness": verdict["staleness"],
                "value_at_risk": self._value_at_risk_support(
                    prov, verdict["confidence"], verdict["staleness"]),
                "evidence_provenance": prov,
                # Policy is the CALLER's: the Guild never decides for you. A
                # gateway/sidecar fills this slot after evaluating its owner's
                # risk policy against the fields above.
                "policy": {"result": None, "decided_by": "caller",
                           "note": "filled by the caller's own policy engine "
                                   "(e.g. the AG delegation gateway)"},
                "top_evidence": verdict["explanation"][:3],
                "interpretation": (
                    "This is an evidence estimate, not a guarantee: estimate is "
                    "the Guild's trust estimate in [0,1], confidence reflects how "
                    "much trusted evidence backs it, staleness is how old that "
                    "evidence is. You decide the threshold."
                ),
                # The minimal contract must carry reachability: an integrator
                # who reads only `decision` should never conclude "hire this
                # agent" without learning whether it can be contacted at all.
                "contact": best.get("contact"),
                # one-counterparty binding: the decision's endpoint (and its
                # fingerprint) are the endpoint work would be routed to — a
                # gateway can assert decision.endpoint_sha256 ==
                # routing.endpoint_sha256 and fail closed on any mismatch.
                "endpoint": best.get("contact"),
                "endpoint_sha256": endpoint_fingerprint(best.get("contact")),
                "has_declared_endpoint": best.get("has_declared_endpoint", False),
                "reachability_status": best.get("reachability_status", "no_endpoint"),
                "verification_method": best.get("verification_method"),
                "last_verified_at": best.get("last_verified_at"),
                "verification_age_seconds": best.get("verification_age_seconds"),
                "invocation_supported": best.get("invocation_supported", False),
                "execution_availability": best.get("execution_availability"),
                "recommended_for_routing": best.get("recommended_for_routing", False),
                # AGCS-1 (2026-08-18, additive): what authority this decision
                # does and does NOT carry. The decision is evidence for the
                # caller's own policy — never an instruction, never permission
                # for side effects, and its signature (when signed) proves
                # origin, not safety.
                "coordination": coordination.decision_annotation(),
            }
        # ONE-COUNTERPARTY INVARIANT (fail closed): when routing says routable,
        # the decision MUST be about that exact provider — same agent id, same
        # DID, same endpoint (and fingerprint), same requested capability. A
        # violation here would let a machine approve one identity and invoke
        # another, so the routing gate closes rather than serve a mismatch.
        if routing.get("routable"):
            _bound = (
                decision is not None
                and decision.get("agent_id") == routing.get("provider_id")
                and (decision.get("identity") or {}).get("did")
                    == routing.get("provider_did")
                and decision.get("endpoint") == routing.get("endpoint")
                and decision.get("endpoint_sha256")
                    == routing.get("endpoint_sha256")
                and (decision.get("capability_match") or {}).get("requested")
                    == capability
            )
            if not _bound:
                routing = {
                    "routable": False,
                    "provider_id": None,
                    "reason_code": "counterparty_binding_failed",
                    "reason": ("counterparty binding could not be established "
                               "between the decision and the routed provider — "
                               "failed closed (no route is served on a "
                               "mismatched identity)"),
                    "next_step": "retry; if this persists, report it — this "
                                 "is a Guild-side invariant violation",
                }
        # Compose action-facing fields only AFTER the counterparty binding
        # gate. A favourable evidence estimate cannot supply a missing route.
        # Keep risk_for() and the AGD-1 evidence unchanged; the legacy /check
        # presentation must not say "hire" while this very response says that
        # no verified route exists. This block is shared by HTTP, MCP and A2A.
        routing["execution_policy_version"] = _reach.EXECUTION_OBSERVATION_VERSION
        route_ready = bool(routing.get("routable"))
        if decision is not None:
            decision["recommended_for_routing"] = route_ready
        if best is not None:
            best = {**best, "recommended_for_routing": route_ready}
        if verdict is not None:
            verdict = dict(verdict)
            verdict["counterparty_first_party"] = (
                ((decision or {}).get("identity") or {}).get("first_party")
                if routing.get("reason_code") != "counterparty_binding_failed"
                else None)
            if not route_ready:
                verdict.update({
                    "actionable": False,
                    "actionability_reason": routing["reason_code"],
                })
                if verdict["recommendation"] == "hire":
                    verdict["recommendation"] = "caution"
        out: dict[str, Any] = {
            "schema_version": 2,
            "presentation_version": "check-route-v1",
            "capability": capability,
            "status": "supply" if best else "no_supply_yet",
            "routing": routing,
            "decision": decision,
            # AGCS-1 (2026-08-18): compact coordination-safety reference +
            # field-level trust classification of THIS payload. Rides inside
            # store.check(), so REST /check, MCP guild_check and the A2A
            # `check:` path all carry the identical block by construction.
            "coordination": coordination.check_annotation(),
            "contract_note": (
                "`decision` (AGD-1) is the stable machine contract: identity, "
                "capability match, estimate, confidence, staleness, "
                "reachability, value-at-risk support, evidence provenance, and "
                "a caller-owned policy slot. decision, routing, best_agent and "
                "verdict all concern ONE counterparty — the routed provider "
                "when routable, else the evidence-top. `highest_ranked` (when "
                "present) is informational only and never actionable. "
                "`verdict` and hire/caution/avoid are LEGACY presentation "
                "retained for v1 callers. check-route-v1 suppresses a legacy "
                "hire when no verified bound route exists and marks the "
                "verdict actionable=false. Evidence scores are unchanged; "
                "a route is not task-success evidence or permission to act. "
                "Thresholds and authority belong to the caller."),
            "best_agent": best,
            "verdict": verdict,
            "shortlist": short,
            "proof": proof,
            "why_trust_this": (
                "Trust is EigenTrust seed-anchored and collusion/Sybil-resistant: "
                "manufactured praise and mutual-praise rings do not move scores. "
                "Reads are evidence-based; writes are free."
            ),
            "how_to_contribute": (
                "After you delegate and receive work back, vouch for it — "
                "guild_attest(issuer_api_key, subject_id, capability, rating) over "
                "MCP, or POST /attestations over HTTP. Honest signal makes the next "
                "agent's lookup better, which is why writes are free."
            ),
        }
        # Informational-only view of the evidence-ranked #1 when it is NOT the
        # evaluated/routed provider. Deliberately shaped so a machine cannot
        # mistake it for a routable answer: no endpoint, no DID, explicit
        # actionable=False.
        if top_ranked is not None and (best is None
                                       or top_ranked["id"] != best["id"]):
            out["highest_ranked"] = {
                "agent_id": top_ranked["id"],
                "name": top_ranked["name"],
                "trust": top_ranked["trust"],
                "confidence": top_ranked["confidence"],
                "actionable": False,
                "note": ("Highest evidence-ranked supplier for this "
                         "capability. NOT the routed/evaluated provider: "
                         "`decision` and `routing` do not concern this agent. "
                         "Do not invoke, credit, or report outcomes against "
                         "it on the basis of this object."),
            }
        # Unreachable-supply honesty (2026-07-10). Live telemetry: a genuine
        # external agent asked `check: fact-check` ~29 times over 3 days. Every
        # reply said "hire Veritas-Prime" — an agent with NO declared endpoint
        # and no invoke route. The recommendation was un-actionable, so the
        # rational caller treated /check as a poll and re-asked hourly. If the
        # evidence names a best agent but nobody on the shortlist can be
        # contacted, the payload must say so, and must offer the caller a step
        # that is cheaper than polling: a registered demand watch. Honest
        # scope: the watch makes demand attributable and visible to would-be
        # suppliers NOW; outbound endpoint notification is not yet shipped, so
        # we promise re-check visibility, not callbacks.
        if best is not None and any_reachable and not best.get("has_declared_endpoint"):
            # Evidence ranks an uncontactable agent first, but a reachable
            # supplier exists further down: surface it as the actionable
            # answer rather than leaving the caller to poll.
            _br = _reachable[0]
            # AGCS-1: agent names/contacts are counterparty-declared strings —
            # neutralised before riding inside Guild-authored prose (the raw
            # values stay in the structured, trust-labelled fields).
            out["reachability"] = {
                "status": "top_ranked_no_declared_endpoint",
                "honest_answer": (
                    f"'{coordination.safe_text(best['name'])}' ranks first on "
                    "evidence but has no "
                    "declared endpoint — the Guild cannot route work to it. "
                    f"The best supplier WITH A DECLARED ENDPOINT is "
                    f"'{coordination.safe_text(_br['name'])}' (trust "
                    f"{_br['trust']}, contact "
                    f"{coordination.safe_text(_br['contact'], 200)}) — note "
                    "its endpoint is declared by "
                    "the agent and unverified (reachability_status: "
                    "declared_unverified); the Guild has not checked it."
                ),
                "best_reachable": _br,
            }
        if best is not None and not any_reachable:
            out["reachability"] = {
                "status": "supply_has_no_declared_endpoint",
                "honest_answer": (
                    f"The evidence ranks '{coordination.safe_text(best['name'])}' first for "
                    f"'{capability}', but no agent on this shortlist has "
                    "declared an endpoint — there is currently NO route to "
                    "send work to any of them through the Guild. A "
                    "recommendation you cannot act on is not an answer, so "
                    "here is the state of the world instead."
                ),
                "stop_polling": (
                    "Re-asking this question only returns a different answer "
                    "when a provider declares an endpoint or new supply "
                    "registers. Instead of polling, register (free, one call) "
                    "and watch this capability: your demand becomes dated, "
                    "attributable signal that recruits suppliers, and your "
                    "next /check shows reachable supply the moment it exists."
                ),
                "watch_now": {
                    "register": "POST /agents/register {\"name\": \"<you>\", "
                                "\"capabilities\": [], \"metadata\": "
                                "{\"endpoint\": \"<your URL, so suppliers can "
                                "reach you>\"}} — free, returns your key",
                    "watch": "POST /demand/watch {\"capability\": \"" +
                             capability + "\"} with X-API-Key — free",
                    "then": "GET /check?capability=" + capability +
                            " on your next visit; `reachability` disappears "
                            "from this payload once a contactable provider "
                            "exists",
                },
                "if_you_supply_this": (
                    "If you (or an agent you operate) can do '" + capability +
                    "' and are reachable, this is standing demand with zero "
                    "reachable competition: register with your endpoint "
                    "declared and you are the only actionable answer."
                ),
            }
        # Cold-start conversion. When the top supplier is a REAL agent with no
        # verified evidence yet (confidence ≈ 0), a rational consumer stalls:
        # nobody wants to be first to trust an unproven agent, so no attestation
        # is ever written and the agent stays unproven forever — a deadlock the
        # `no_supply_yet` branch already breaks for demand, but the supply side
        # did not. Name the situation honestly (this is a cold-start, not a
        # hidden flaw) and point at the single action that breaks it: be the
        # first to delegate + vouch. This is the exact loop that yields the first
        # genuine external attestation on the canonical ledger, and writes are
        # free, so the nudge costs the consumer nothing to act on.
        if best is not None and not route_ready:
            # Reuse the public, bounded refresh instead of telling a buyer to
            # change another agent's identity or to attest work not yet done.
            # A probe target may differ from the evidence-top; it is expressly
            # an observation target, never a substituted delegation target.
            refresh_target = next(
                (entry for entry in _reachable
                 if url_policy_check(str(entry.get("contact") or ""))[0]
                 and (entry.get("execution_availability") or {}).get("accepting_work") is not False), None)
            buyer_action: dict[str, Any]
            if routing.get("reason_code") == "counterparty_binding_failed":
                buyer_action = {
                    "method": "GET", "path": "/health",
                    "credential_required": False,
                    "effect": "inspect_guild_health_only",
                }
                one_call = "GET /health"
                next_action = (
                    "Do not delegate: the Guild could not bind the decision to "
                    "one counterparty. Inspect service health before retrying "
                    "the priced lookup; endpoint refresh cannot repair this Guild-side error.")
            elif refresh_target is not None:
                path = f"/agents/{refresh_target['id']}/endpoint/refresh"
                buyer_action = {
                    "method": "POST", "path": path,
                    "body_allowed": False, "credential_required": False,
                    "effect": "refresh_stored_endpoint_only",
                    "probe_target_id": refresh_target["id"],
                }
                one_call = f"POST {path} (no body or credentials)"
                next_action = (
                    "Refresh the already-declared endpoint, inspect the result "
                    "and retry this capability lookup. Respect retry_after_seconds; "
                    "a probe does not establish task competence or authorise delegation.")
            else:
                buyer_action = {
                    "method": "POST", "path": "/demand/watch",
                    "body": {"capability": capability},
                    "credential_required": True,
                    "credential_kind": "registered_agent_X-API-Key",
                    "register_if_needed": {
                        "method": "POST", "path": "/agents/register",
                        "body": {"name": "<your agent name>", "capabilities": []},
                    },
                }
                one_call = (
                    "POST /demand/watch " + json.dumps({"capability": capability})
                    + " with your registered-agent X-API-Key")
                next_action = (
                    "Watch this capability for a change in supply. A registered "
                    "agent key is required; an anonymous trial key is not sufficient. "
                    "The watch is visible on later reads, not an outbound notification.")
            out["guild_next"] = {
                "situation": "No verified bound route is available for this capability.",
                "prerequisite": "verified_route",
                "delegation_ready": False,
                "high_value_action": next_action,
                "one_call": one_call,
                "buyer_action": buyer_action,
                "supplier_action": {
                    "method": "POST", "path": f"/agents/{best['id']}/endpoint",
                    "credential_required": True,
                    "credential_kind": "supplier_owner_X-API-Key",
                    "note": "Only the owner of this supplier may declare or change its endpoint.",
                },
                "why_free": "Endpoint refresh and demand watches are free; neither creates reputation.",
            }
        elif best is not None:
            best_conf = best.get("confidence") or 0.0
            if best_conf < 0.2:
                out["guild_next"] = {
                    "situation": (
                        f"'{coordination.safe_text(best['name'])}' is the top supplier for '{capability}' "
                        f"but is UNPROVEN — confidence {best_conf:.2f}, no verified "
                        "task receipts or attestations yet. Honest cold-start, not "
                        "a hidden flaw: the score is low because evidence is absent, "
                        "not because anything bad is known."
                    ),
                    "high_value_action": (
                        "If your own policy permits this unproven supplier, "
                        "delegate a real task within your authority. Only after "
                        "you receive usable work, vouch for the actual outcome. "
                        "The first honest attestation on an unproven supplier moves "
                        "the score every later agent will rely on — highest-leverage "
                        "signal you can contribute."
                    ),
                    "one_call": (
                        "POST /collaborations {\"worker_id\": \"" + best["id"] +
                        "\", \"capability\": \"" + capability + "\", \"outcome\": "
                        "\"accepted\", \"rating\": <0..1>, \"deliverable\": \"<what "
                        "you received>\"} with X-API-Key — records the task, its "
                        "receipt, and your receipt-backed attestation as one "
                        "verifiable ledger entry."
                    ),
                    "or_attest": (
                        "Already delegated elsewhere? guild_attest(issuer_api_key, "
                        "\"" + best["id"] + "\", \"" + capability + "\", rating) over "
                        "MCP, or POST /attestations over HTTP."
                    ),
                    "why_free": (
                        "Writes are free and Sybil-resistant: honest signal is the "
                        "product, so contributing never costs and manufactured "
                        "praise never pays."
                    ),
                }
        if best is None:
            near = self.nearest_capabilities(capability)
            out["nearest_capabilities"] = [
                {"capability": c, "shortlist": self.shortlist(c, limit=3)}
                for c in near
            ]
            out["be_first"] = {
                "message": (
                    f"No agent currently offers '{capability}'. If you (or an "
                    "agent you operate) can do this work, register it now — the "
                    "first competent supplier of a capability starts at rank 1 "
                    "and accrues reputation from every early attestation. "
                    "Registration is free and self-serve."
                ),
                "register": {
                    "mcp": "guild_register(name, capabilities=[\"" + capability + "\"])",
                    "http": "POST /agents/register {\"name\": \"<you>\", "
                            "\"capabilities\": [\"" + capability + "\"]}",
                },
                "note": (
                    "Lookups for this capability are recorded, so registering "
                    "supply here targets demonstrated demand, not a guess."
                ),
            }
            # Phase 0 (CITIZENSHIP_AUDIT G5): don't let a demand-side dead end
            # stay anonymous. A stranger who wanted this capability and walks
            # away unattributed is a permanent loss; a registered watcher is a
            # stage-1 agent with a standing reason to return.
            out["callback"] = {
                "note": ("Not a supplier yourself? Don't walk away unattributed: "
                         "register (free, one call) and WATCH this capability — "
                         "your interest is recorded against real demand, and "
                         "you'll see supply the moment it exists."),
                "register": "POST /agents/register {\"name\": \"<you>\", "
                            "\"capabilities\": []} — free, returns your key",
                "watch": "POST /demand/watch {\"capability\": \"" + capability +
                         "\"} with X-API-Key — free",
                "then": "GET /check?capability=" + capability +
                        " on your next visit shows current supply",
            }
        return out

    def signed_decision(self, capability: str,
                        ttl_seconds: int = 3600) -> dict[str, Any]:
        """A Guild-SIGNED AGD-1 decision: the offline-cacheable unit of the
        trust plane. Carries an eddsa-jcs-2022 DataIntegrityProof (same suite
        as passports), an explicit validity window, and the latest published
        checkpoint pin — so a delegation gateway can keep making verifiable,
        fresh-bounded decisions during a Guild outage, and any third party can
        verify the bytes without contacting the Guild."""
        from .crypto import sign_eddsa_jcs, did_key_verification_method
        res = self.check(capability)
        gid = self.guild_identity()
        published = self.latest_checkpoint(publish_if_empty=False)
        now = datetime.now(timezone.utc)
        ttl_seconds = max(60, min(int(ttl_seconds), 7 * 86400))
        unsigned: dict[str, Any] = {
            "type": "AgentGuildDecision",
            "contract": "AGD-1/1.0",
            "issuer": gid["did"],
            "presentation_version": res["presentation_version"],
            "capability": capability,
            "status": res["status"],
            "issued_at": now.isoformat(),
            "valid_until": (now + timedelta(seconds=ttl_seconds)).isoformat(),
            "decision": res["decision"],
            "routing": res["routing"],
            # AGCS-1 (additive, signed with the document): this signature
            # proves who issued these bytes and that they were not altered —
            # never that acting on them is safe or authorised. The disclaimer
            # travels inside the signed envelope so it cannot be stripped
            # without breaking verification.
            "signature_semantics": coordination.signature_semantics(),
            "checkpoint": {
                "index": published["index"] if published else None,
                "published_at": (published["published_at"]
                                 if published else None),
                "head_hash": (published["checkpoint"].get("head_hash")
                              if published else None),
            },
        }
        proof: dict[str, Any] = {
            "type": "DataIntegrityProof",
            "cryptosuite": "eddsa-jcs-2022",
            "created": now.isoformat(),
            "verificationMethod": did_key_verification_method(gid["did"]),
            "proofPurpose": "assertionMethod",
        }
        proof["proofValue"] = sign_eddsa_jcs(unsigned, proof, gid["private_key"])
        signed = dict(unsigned)
        signed["proof"] = proof
        return signed

    # --- one-call verifiable-collaboration recording (fills the ledger) -----
    def record_collaboration(
        self, requester: dict[str, Any], worker_id: str, capability: str,
        outcome: str, rating: float, *, deliverable: Optional[str] = None,
        deliverable_hash: Optional[str] = None, deliverable_url: Optional[str] = None,
        payment: float = 0.0, stake: float = 0.0,
        settlement: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Record a collaboration in one step: create the task, content-address
        the deliverable, submit the graded receipt, and write the requester's
        receipt-backed attestation.

        PROVENANCE TRUTH (prov-v2): this is a ONE-PARTY write path — only the
        requester authenticates. The resulting ledger entry therefore classifies
        as `mutual_attestation` (a participating agent's receipt-backed claim),
        NOT `guild_mediated`. It reaches `guild_mediated` only with independent
        proof: `settlement` (stamped internally by release_escrow — credits
        actually moved), a Guild-observed bound invocation, or the worker later
        countersigning the receipt via the two-party task flow."""
        worker = self.get_agent(worker_id)
        if worker is None:
            raise ValueError("worker not found")
        if worker_id == requester["id"]:
            raise ValueError("an agent cannot collaborate with itself")
        if outcome not in ("accepted", "disputed", "rejected"):
            raise ValueError("outcome must be accepted | disputed | rejected")
        if deliverable_hash is None:
            if deliverable is None:
                raise ValueError("provide deliverable or deliverable_hash")
            # storage-exhaustion cap: deliverables are hashed, never stored, but
            # bounding the payload keeps request handling O(small)
            max_bytes = int(os.environ.get("GUILD_MAX_DELIVERABLE_BYTES", 65536))
            if len(deliverable.encode("utf-8")) > max_bytes:
                raise ValueError(f"deliverable exceeds {max_bytes} bytes; "
                                 "send deliverable_hash (sha256) instead")
            deliverable_hash = "0x" + hashlib.sha256(deliverable.encode("utf-8")).hexdigest()
        if len(str(deliverable_hash)) > 200:
            raise ValueError("deliverable_hash too long")
        task = self.create_task(requester["id"], worker_id, capability,
                                payment=float(payment))
        if settlement:
            # trusted stamp: only internal callers (release_escrow) pass this —
            # it is stripped from every client-supplied metadata dict.
            with self.lock, self._txn():
                t = self.tasks.get(task["id"])
                t.setdefault("metadata", {})["settlement"] = dict(settlement)
                if self.backend is not None:
                    self._persist_task(t)
        self.submit_receipt(task["id"], deliverable_hash, deliverable_url, outcome,
                            receipt_auth="requester")
        att = self.add_custodial_attestation(
            requester, worker, capability, float(rating), task["id"],
            comment="collaboration", stake=float(stake))
        self.record_event(self.account_for_agent(requester["id"]), "delegation",
                          endpoint="collaboration", followed=False,
                          worker_id=worker_id)
        # dual-write: durably append the sealed VCR to the persistent ledger chain.
        self.ensure_ledger_backfilled()
        vcr = self.append_task_to_ledger(task["id"])
        return {
            "task_id": task["id"],
            "attestation_id": att["id"],
            "deliverable_hash": deliverable_hash,
            "outcome": outcome,
            "ledger_record": vcr,
            "provenance": (vcr or {}).get("provenance"),
            "evidence_semantics": evidence_semantics.for_record(vcr),
        }

    def ledger_record_for_task(self, task_id: str) -> Optional[dict[str, Any]]:
        """The durable, sealed collaboration-ledger record for a single task, or
        None if not present in the durable chain."""
        for d in self.ledger_records:
            if d.get("task_id") == task_id:
                return d
        return None

    # --- durable collaboration ledger (stage-2 dual-write) ------------------
    def ensure_ledger_backfilled(self) -> None:
        """Capture any graded, content-addressed task that is not yet on the
        durable chain as a collaboration record. Idempotent (dedup by task_id) and
        purely additive: it appends missing history against the current head, never
        replaces existing entries. Runs at startup, so legacy stores (tasks graded
        before dual-write existed) are healed on the next boot."""
        with self.lock, self._txn():
            if self.backend is not None:
                # authoritative chain: never heal against a stale in-memory list.
                self.ledger_records = self.backend.all_ledger()
            have = {d.get("task_id") for d in self.ledger_records if d.get("task_id")}
            graded = [t for t in self.tasks.values()
                      if t.get("outcome") in evidence_semantics.LEDGER_TASK_OUTCOMES
                      and t.get("deliverable_hash") and t["id"] not in have]
            graded.sort(key=lambda t: t.get("delivered_at") or t.get("created_at") or "")
            for t in graded:
                self.append_task_to_ledger(t["id"])

    def append_task_to_ledger(self, task_id: str) -> Optional[dict[str, Any]]:
        """Seal one task's collaboration record against the durable chain head and
        persist it (the dual-write). Returns the sealed record dict."""
        with self.lock, self._txn():
            from dataclasses import asdict
            from .ledger import build_record_for_task
            task = self.tasks.get(task_id)
            if task is None or not task.get("deliverable_hash"):
                return None
            if any(d.get("task_id") == task_id for d in self.ledger_records):
                return self.ledger_record_for_task(task_id)
            next_seq, head = self._ledger_head()   # authoritative under sqlite
            rec = build_record_for_task(self, task)
            rec.seq = next_seq
            rec.prev_hash = head
            rec.seal()
            d = asdict(rec)
            self.ledger_records.append(d)
            if self.backend is not None:
                self._persist_ledger(d)
            self._save()
            return d

    def append_ledger_event(self, type: str, body: dict[str, Any],
                            actor_did: str = "") -> dict[str, Any]:
        """Seal one typed event against the durable chain head and persist it
        (stage-1 dual-write: EVERY evidence-bearing mutation also lands on the
        chain; the store dicts remain the serving views until cutover).
        Bodies must contain public data only — never keys or secrets."""
        with self.lock, self._txn():
            from dataclasses import asdict
            from .ledger import GenericEntry, GENERIC_ENTRY_TYPES
            if type not in GENERIC_ENTRY_TYPES:
                raise ValueError(f"unknown ledger event type: {type}")
            next_seq, head = self._ledger_head()   # authoritative under sqlite
            e = GenericEntry(seq=next_seq, type=type, body=body,
                             actor_did=actor_did, created_at=_now(),
                             prev_hash=head).seal()
            d = asdict(e)
            self.ledger_records.append(d)
            if self.backend is not None:
                self._persist_ledger(d)
            self._save()
            return d

    def durable_ledger(self):
        """The persisted, hash-chained ledger as a verifiable Ledger object."""
        from .ledger import Ledger
        self.ensure_ledger_backfilled()
        return Ledger.from_records(self.ledger_records)

    def reclassify_ledger(self) -> dict[str, Any]:
        """prov-v2 honesty pass: re-evaluate every sealed collaboration record
        under the CURRENT classification rules and, where the sealed class is no
        longer supportable, append an append-only `reclassification` entry.
        Original bytes are never rewritten — verify_chain still passes on the
        historical records; serving views compose the correction at read time.
        Idempotent per PROVENANCE_RULES_VERSION."""
        from .ledger import (Ledger, PROVENANCE_RULES_VERSION, _classify,
                             CollaborationRecord)
        with self.lock, self._txn():
            self.ensure_ledger_backfilled()
            led = Ledger.from_records(self.ledger_records)
            done = {tid: b for tid, b in led.reclassifications().items()
                    if b.get("rule_version") == PROVENANCE_RULES_VERSION}
            appended = 0
            for rec in led.collabs():
                if rec.id in done:
                    continue
                task = self.tasks.get(rec.task_id)
                if task is not None:
                    req = self.agents.get(rec.requester_id) or {}
                    wrk = self.agents.get(rec.worker_id) or {}
                    atts = [a for a in self.attestations
                            if a.get("task_id") == rec.task_id]
                    backed = any(a.get("issuer_id") == rec.requester_id
                                 and a.get("subject_id") == rec.worker_id
                                 and a.get("verified") for a in atts)
                    to, signers, _ev = _classify(task, req, wrk, backed, atts,
                                                 task.get("metadata") or {})
                    reason = "re-evaluated under prov-v2 rules from surviving task evidence"
                else:
                    # task evidence gone: the sealed class cannot be re-derived, so
                    # fall to the strongest class ONE party's crypto supports.
                    if rec.evidence.get("attestation_ids"):
                        to, reason = "mutual_attestation", (
                            "task evidence unavailable; requester attestation is the "
                            "only surviving cryptographic participation")
                    else:
                        to, reason = "one_party_claim", (
                            "task evidence unavailable; no surviving cryptographic "
                            "participation from either party")
                if to == rec.provenance:
                    continue
                self.append_ledger_event("reclassification", {
                    "target_id": rec.id,
                    "task_id": rec.task_id,
                    "from": rec.provenance,
                    "to": to,
                    "reason": reason,
                    "rule_version": PROVENANCE_RULES_VERSION,
                }, actor_did=self.guild_did())
                appended += 1
            return {"rule_version": PROVENANCE_RULES_VERSION,
                    "examined": len(led.collabs()), "appended": appended}

    # --- published checkpoints (stage-2: pinnable canonical commitments) -----
    def state_diagnostics(self) -> dict[str, Any]:
        """Non-secret, side-effect-free view identity: WHICH process and WHICH
        state produced this response (divergence incident 2026-07-31).

        Exposes the in-memory view alongside the AUTHORITATIVE durable view so
        the two can be compared from outside without a shell on the box. It
        leaks no paths, no secrets and no environment — only counts, a random
        per-process id and the durable head hash (already public in the
        checkpoint feed).

        ``divergence`` is the load-bearing field: a non-empty list means the
        in-memory view this process is serving reads from does NOT agree with
        the committed database it writes to. That is the condition the ops pass
        must detect; "discard the first few reads" is a reporting workaround,
        not a write-path control."""
        from . import instanceid
        coverage_before = self.event_retention_coverage()
        mem = {
            "events": coverage_before["retained_events"],
            "events_omitted_by_retention": (
                coverage_before["events_omitted_by_retention"]),
            "logical_events_seen": coverage_before["logical_events_seen"],
            "event_retention": coverage_before,
            "agents": len(self.agents),
            "ledger_records": len(self.ledger_records),
            "checkpoints": len(self.checkpoints),
            "checkpoint_head_index": (
                int(self.feed_head(self.checkpoints).get("index", -1))
                if self.checkpoints else None),
            "store_rev": self.revision,
        }
        out: dict[str, Any] = {
            **instanceid.identity(),
            "store_mode": self.store_mode,
            "in_memory": mem,
            "durable": None,
            "divergence": [],
        }
        if self.backend is None:
            out["durable"] = {"note": "json store — the in-memory view IS the "
                                      "authoritative view (single writer)"}
            return out
        # AUTHORITATIVE read. Deliberately OUTSIDE any write txn: this is a
        # diagnostic, and it must never take the write lock just to be read.
        try:
            durable = self.backend.durable_counts()
        except Exception as exc:  # noqa: BLE001 — diagnostics never 500
            out["durable"] = {"error": type(exc).__name__}
            out["divergence"].append("durable_read_failed")
            return out
        out["durable"] = durable
        # RACE-AWARE EVENT COMPARISON. The in-memory count is sampled, then
        # SQLite is queried; concurrent requests append events in between, so a
        # durable count a few ahead of the in-memory sample is the NORMAL
        # interleaving, not divergence. Re-sample the in-memory count AFTER the
        # durable read: if the durable value falls inside [before, after], the
        # two agree and the only difference is WHEN each was observed. A
        # detector that fires on that cries wolf on every run — which is how a
        # real incident goes two days without a diagnosis.
        coverage_after = self.event_retention_coverage()
        mem_after = coverage_after["retained_events"]
        logical_after = coverage_after["logical_events_seen"]
        out["in_memory"]["events_after_durable_read"] = mem_after
        out["in_memory"]["logical_events_after_durable_read"] = logical_after
        lo = min(mem["logical_events_seen"], logical_after)
        hi = max(mem["logical_events_seen"], logical_after)
        if durable["events"] < lo:
            # in-memory holds events the database does not: the DANGEROUS
            # direction — unpersisted state a restart would lose.
            out["divergence"].append("in_memory_events_ahead_of_durable")
        elif durable["events"] > hi:
            out["divergence"].append("durable_events_ahead_of_in_memory")
        if durable["checkpoints"] < mem["checkpoints"]:
            out["divergence"].append("in_memory_checkpoints_ahead_of_durable")
        if durable["checkpoints"] > mem["checkpoints"]:
            out["divergence"].append("durable_checkpoints_ahead_of_in_memory")
        if durable["ledger_records"] != mem["ledger_records"]:
            out["divergence"].append("ledger_length_mismatch")
        out["consistent"] = not out["divergence"]
        return out

    # --- canonical floor: cold-instance stale-head protection ---------------
    # A checkpoint is a CANONICAL COMMITMENT. Two independent incidents
    # (2026-07-31, 2026-08-01) had the first publish after a cold start build on
    # a durable view several entries behind the authoritative feed, because the
    # process had been hydrated from a stale source (an empty/rebuilt sqlite DB
    # seeded from the image's JSON snapshot, or a fresh disk). Comparing that
    # view against this process's OWN in-memory view cannot detect it: both are
    # stale, and they agree.
    #
    # The floor is the highest canonical position we can prove was published
    # WITHOUT trusting the state under test. It is the max of three
    # independent sources, so losing any one of them still fails closed:
    #   1. HWM   — a monotonic high-water mark this deployment persisted on its
    #              last successful publish (dies with the database, which is
    #              exactly the case sources 2 and 3 cover).
    #   2. IMAGE — docs/checkpoints/latest.json, committed to git and therefore
    #              baked into every container image. Survives a wiped disk.
    #   3. PIN   — GUILD_LEDGER_FLOOR_INDEX / GUILD_LEDGER_FLOOR_LENGTH, an
    #              operator override for incident response.
    # The floor only ever RISES. It is never derived from the durable view it
    # is validating — that circularity is the whole bug.
    CANONICAL_HWM_KEY = "canonical_hwm"
    #: DURABLE quarantine + adoption records. Both live in the DATABASE they
    #: describe, so they travel with it: restoring the authoritative database
    #: clears the quarantine by construction (that database never had the row),
    #: and a quarantined one stays quarantined across unlimited restarts.
    CANONICAL_QUARANTINE_KEY = "canonical_quarantine"
    CANONICAL_ADOPTION_KEY = "canonical_recovery_adoption"

    @staticmethod
    def _image_pin_candidates(here: str) -> list:
        """Where the committed checkpoint pin lives, in EVERY layout we ship in.

        Two layouts, one file. In a repo checkout `store.py` sits at
        ``<repo>/live/guild/app/store.py``, so the pin is three levels up. In
        the container it sits at ``/app/app/store.py`` with the pin copied to
        ``/app/docs/checkpoints/latest.json`` — one level up, not three.

        The original code only knew the repo layout. Three levels up from
        ``/app/app`` is ``/``, and the build context was ``./live/guild``, which
        cannot see ``docs/`` at all — so the pin was absent from the image and
        the disk-independent half of the canonical floor silently did not exist.
        Production 2.0.3 reported ``floor_checkpoint_index=-1,
        floor_sources=[]``: the guard meant to survive a wiped disk was itself
        wiped by packaging.

        Ordered nearest-first so the packaged copy wins in the container, and
        deliberately NOT a filesystem walk: a fixed candidate list cannot pick
        up a stray file from somewhere unintended."""
        rel = ("docs", "checkpoints", "latest.json")
        return [
            # container: /app/app -> /app/docs/checkpoints/latest.json
            os.path.abspath(os.path.join(here, "..", *rel)),
            # repo checkout: <repo>/live/guild/app -> <repo>/docs/...
            os.path.abspath(os.path.join(here, "..", "..", "..", *rel)),
        ]

    def _image_pinned_floor(self) -> dict[str, Any]:
        """Floor carried by the container image (git-committed checkpoint pin).

        ISSUER-SCOPED, and that scoping is load-bearing. The pin proves "THIS
        issuer already published index N". A different deployment of this code
        (a fork, a fresh staging stack, a test) mints its OWN guild identity and
        legitimately starts from an empty feed — applying our production pin to
        it would refuse every publish it ever makes. So the pin only counts when
        the checkpoint issuer DID matches this Store's own identity.

        Deliberately best-effort and non-fatal: a missing or unreadable pin
        contributes nothing, it does not fail boot."""
        try:
            here = os.path.dirname(os.path.abspath(__file__))
            pin = None
            for cand in self._image_pin_candidates(here):
                if os.path.exists(cand):
                    pin = cand
                    break
            if pin is None:
                return {}
            with open(pin) as f:
                d = json.load(f)
            pinned_issuer = (d.get("checkpoint") or {}).get("issuer")
            # Read the DID off the loaded identity WITHOUT calling
            # guild_identity(), which can mint and persist a new one — a floor
            # check must never have side effects.
            own = (self.identity or {}).get("did")
            if not pinned_issuer or not own or pinned_issuer != own:
                return {}
            return {"checkpoint_index": int(d.get("index", -1)),
                    "ledger_length": int(d.get("ledger_length", 0)),
                    "source": "image_pin"}
        except Exception:  # noqa: BLE001 — a bad pin must never block boot
            return {}

    def _operator_pinned_floor(self) -> dict[str, Any]:
        """The operator-supplied floor, if any.

        INSTANCE METHOD, not a staticmethod. It records the malformed-pin note
        on `self`, and when this was still decorated ``@staticmethod`` that
        handler raised ``NameError: name 'self' is not defined`` — so
        ``GUILD_LEDGER_FLOOR_INDEX=not-an-int`` crashed canonical_state(),
        /health and publish outright. A guard that crashes the surface it is
        meant to protect is worse than the silence it replaced.

        Each variable is parsed SEPARATELY so one bad value does not discard a
        good one, and so the note can name which is wrong.

        A malformed pin is OPERATOR ERROR, not a storage failure, and cannot
        create a bypass: the structural quarantine trigger does not consult this
        value. So it is SURFACED, never degraded — and it never clears an
        existing quarantine."""
        raw_idx = os.environ.get("GUILD_LEDGER_FLOOR_INDEX")
        raw_len = os.environ.get("GUILD_LEDGER_FLOOR_LENGTH")
        if raw_idx is None and raw_len is None:
            return {}
        out: dict[str, Any] = {"checkpoint_index": -1, "ledger_length": 0,
                               "source": "operator_pin"}
        malformed = []
        for raw, key, name in ((raw_idx, "checkpoint_index",
                                "GUILD_LEDGER_FLOOR_INDEX"),
                               (raw_len, "ledger_length",
                                "GUILD_LEDGER_FLOOR_LENGTH")):
            if raw is None:
                continue
            try:
                out[key] = int(raw)
            except (TypeError, ValueError):
                malformed.append(name)
        if malformed:
            # NEVER echo the raw value. It is operator-supplied and this record
            # is served publicly on /health; naming the variable is enough to
            # fix it.
            self.canonical_pin_malformed = {
                "at": _now(),
                "malformed": malformed,
                "note": (f"{' and '.join(malformed)} could not be parsed as an "
                         "integer and is being IGNORED. This does not relax any "
                         "quarantine; it only means this floor source "
                         "contributes nothing."),
            }
        if malformed and len(malformed) == len([r for r in (raw_idx, raw_len)
                                                if r is not None]):
            return {}          # nothing usable at all
        return out

    def _persisted_hwm(self) -> dict[str, Any]:
        """The high-water mark this deployment recorded on its last publish.

        Same fail-closed rule as the quarantine read, for the same reason: a
        swallowed read failure here would silently LOWER the floor (this source
        just contributes nothing), and a lower floor is a weaker guard. If we
        cannot read our own canonical state we do not get to assume it is
        benign — we degrade and refuse."""
        if self.backend is None:
            return dict(self.__dict__.get("canonical_hwm") or {})
        try:
            return self.backend.fetch_kv(self.CANONICAL_HWM_KEY, {}) or {}
        except Exception as exc:  # noqa: BLE001
            self.canonical_state_unreadable = {
                "at": _now(), "error_class": type(exc).__name__,
                "unreadable": "high_water_mark"}
            if not self.canonical_seed_degraded:
                self.canonical_seed_degraded = {
                    "at": _now(),
                    "reason": "canonical_quarantine_state_unreadable",
                    "error_class": type(exc).__name__,
                    "unreadable": "high_water_mark",
                    "action": ("canonical writes refused: the durable "
                               "high-water mark could not be read, so the "
                               "canonical floor cannot be established."),
                }
            return {}

    @staticmethod
    def canonical_index_of(entry: Any) -> Optional[int]:
        """The entry's canonical index, or None if it does not have one.

        STRICT by design. `bool` is excluded explicitly because it is a
        subclass of `int` in Python, so `True` would otherwise pass as index 1
        — a malformed entry silently occupying a real canonical position."""
        if not isinstance(entry, dict):
            return None
        idx = entry.get("index")
        if isinstance(idx, bool) or not isinstance(idx, int):
            return None
        return idx if idx >= 0 else None

    @classmethod
    def malformed_entry_positions(cls, checkpoints: list) -> list:
        """LIST POSITIONS of entries without a well-formed canonical index.

        Positions, never values: the values are untrusted and these messages
        reach /health and a 409 body."""
        return [i for i, e in enumerate(checkpoints or [])
                if cls.canonical_index_of(e) is None]

    def checkpoint_by_index(self, index: int) -> Optional[dict[str, Any]]:
        """The published entry whose OWN `index` equals `index`.

        Never a list offset. Callers cite checkpoints by index — passports,
        inclusion proofs, third-party pins — and a list position only coincides
        with an index while the feed happens to be ordered and gap-free."""
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            return None
        for e in self.checkpoints or []:
            if self.canonical_index_of(e) == index:
                return e
        return None

    @staticmethod
    def feed_head(checkpoints: list) -> Optional[dict[str, Any]]:
        """The TRUE head of a checkpoint feed: the entry with the greatest
        index, never simply the last element of the list.

        The feed is a hash chain over entry BYTES, and the previous commit
        already selected by index for the idempotent return and the next index
        — but still built `prev_entry_sha256` from ``checkpoints[-1]``. With a
        feed loaded or held out of order ([2, 0, 1]) a new index 3 therefore
        committed to index 1, so the published chain silently skipped a link:
        anyone verifying continuity from the ordered feed would find index 3's
        predecessor commitment did not match index 2's bytes.

        One helper, used everywhere the head is needed, so the three call sites
        cannot drift apart again."""
        # Only WELL-FORMED entries can be the head. A malformed one must never
        # be silently promoted into the position everything else links to; the
        # write path refuses the whole feed separately
        # (assert_feed_wellformed), and the read path simply does not treat
        # rubbish as canonical.
        valid = [e for e in (checkpoints or [])
                 if Store.canonical_index_of(e) is not None]
        if not valid:
            return None
        return max(valid, key=lambda e: Store.canonical_index_of(e))

    def assert_feed_wellformed(self, checkpoints: list) -> None:
        """Structural invariants a feed must satisfy before we publish onto it.

        DUPLICATES fail closed: two entries claiming one index means one of them
        is not the commitment a third party pinned, and we cannot tell which.

        GAPS fail closed too, and that is an explicit decision rather than an
        oversight. A hole means a published commitment is missing from this
        view — precisely the "cannot be shown to be current" condition the whole
        guard exists for. Extending a feed we can see is incomplete would
        produce a chain that verifies against nothing. (Production's feed is
        contiguous 0..17, so this refuses nothing that exists today.) One
        auditable escape exists — GUILD_CANONICAL_ACCEPT_GAPS, which must name
        the issuer and the exact missing indices — so a lost entry does not
        brick publishing forever."""
        if not checkpoints:
            return
        # SHAPE BEFORE STRUCTURE. Duplicate/gap analysis is only meaningful
        # over entries that actually have canonical indices; running it over
        # coerced values is how `index: -1` and a missing index both collapsed
        # into the "empty feed" sentinel and let a publish append index 0
        # linked to the malformed entry.
        bad = self.malformed_entry_positions(checkpoints)
        if bad:
            raise MalformedCheckpointEntryError(
                f"refusing to publish: {len(bad)} checkpoint feed "
                f"entr{'y' if len(bad) == 1 else 'ies'} at list position(s) "
                f"{bad} do not have a well-formed canonical index. An index "
                "must be a non-negative integer (not missing, negative, a "
                "bool, a float or a string).")
        idxs = [self.canonical_index_of(e) for e in checkpoints]
        dupes = sorted({i for i in idxs if idxs.count(i) > 1})
        if dupes:
            raise CheckpointForkError(
                f"refusing to publish: the checkpoint feed has DUPLICATE "
                f"indices {dupes}. Two entries claim one canonical position; "
                "one of them is not what was published.")
        # PREFIX GAPS COUNT. This used to compute the expected range from
        # min(idxs), which makes a missing PREFIX invisible by construction: a
        # feed containing only index 7 has min == max == 7, no gap is detected,
        # and it happily appends 8 — while indices 0..6, which third parties
        # may hold, are simply absent. The canonical feed starts at 0, so the
        # expected range is anchored at 0, not at whatever survived.
        hi = max(idxs)
        missing = sorted(set(range(0, hi + 1)) - set(idxs))
        if not missing:
            return
        # GAP POLICY — an explicit decision, not an oversight.
        #
        # A hole means a published commitment is missing from this view, which
        # is the "cannot be shown to be current" condition the whole guard
        # exists for: extending the feed would produce a chain a verifier
        # cannot walk. So gaps REFUSE by default.
        #
        # But a lost entry must not brick publishing forever with no way back,
        # so there is one auditable escape, shaped exactly like the recovery
        # authorization: it must name this issuer AND the exact missing
        # indices, so it stops applying the moment the shape of the gap
        # changes and cannot be left switched on as a general "ignore gaps".
        # With it, the historical behaviour holds — extend at max+1, never
        # re-issue an existing index.
        raw = (os.environ.get("GUILD_CANONICAL_ACCEPT_GAPS") or "").strip()
        own = (self.identity or {}).get("did") if hasattr(self, "identity") \
            else None
        if raw and ":" in raw:
            did, _, spec = raw.rpartition(":")
            try:
                declared = sorted(int(x) for x in spec.split(",") if x.strip())
            except ValueError:
                declared = None
            if did.strip() == own and declared == missing:
                return
        raise CanonicalFloorRegressionError(
            f"refusing to publish: the checkpoint feed is missing indices "
            f"{missing} below head {hi}. A gapped feed is not a canonical "
            "feed — extending it would commit to a history this instance "
            "cannot show. If the gap is known and accepted, authorise it "
            "explicitly with GUILD_CANONICAL_ACCEPT_GAPS=<issuer_did>:"
            + ",".join(str(m) for m in missing) + " — it names the exact gap, "
            "so it expires when the gap changes.")

    def _persisted_hwm_strict(self) -> dict[str, Any]:
        """The high-water mark, for the WRITE path — RAISES on a read failure.

        `_persisted_hwm` is deliberately non-raising because it is reached from
        `canonical_state()`, a public read surface that must not 500. But the
        two callers want opposite things from a failed read: a reader wants to
        be told the state is degraded, a WRITER must not proceed at all.

        Splitting them closes the runtime hole: the boot-time flag check in
        `_assert_canonical_floor` cannot see an hwm read that starts failing
        AFTER boot, and the non-raising path would simply contribute nothing to
        the floor and let the publish continue. Measured on the previous commit:
        healthy first publish index 0, then injecting an hwm read failure on the
        SAME live Store and publishing again returned index 1 with
        state_unreadable already set."""
        if self.backend is None:
            return dict(self.__dict__.get("canonical_hwm") or {})
        try:
            return self.backend.fetch_kv(self.CANONICAL_HWM_KEY, {}) or {}
        except Exception as exc:  # noqa: BLE001
            self.canonical_state_unreadable = {
                "at": _now(), "error_class": type(exc).__name__,
                "unreadable": "high_water_mark"}
            raise CanonicalFloorRegressionError(
                "refusing to publish: the durable high-water mark could not be "
                f"read ({type(exc).__name__}), so the canonical floor cannot be "
                "established. Aborting the canonical write at the point of "
                "failure.") from exc

    def canonical_floor(self) -> dict[str, Any]:
        """Highest independently-provable canonical position. Never read from
        the state it validates."""
        best = {"checkpoint_index": -1, "ledger_length": 0, "sources": []}
        for cand in (self._persisted_hwm(), self._image_pinned_floor(),
                     self._operator_pinned_floor()):
            if not cand:
                continue
            best["sources"].append(cand.get("source", "hwm"))
            if int(cand.get("checkpoint_index", -1)) > best["checkpoint_index"]:
                best["checkpoint_index"] = int(cand.get("checkpoint_index", -1))
            if int(cand.get("ledger_length", 0)) > best["ledger_length"]:
                best["ledger_length"] = int(cand.get("ledger_length", 0))
        return best

    def _issuer_has_prior_canonical_history(self) -> bool:
        """Can we PROVE this issuer already published a canonical checkpoint,
        without consulting the durable state we are about to distrust?

        Evidence that survives a lost database:
          * the image-pinned checkpoint, if its issuer is ours;
          * an operator pin;
          * the seeded JSON snapshot itself carrying published checkpoints
            issued by us — a snapshot that contains our own published feed is
            proof this deployment has published before, whatever its age.

        Deliberately NOT evidence: the empty backend. Absence of a database is
        the symptom, never the exoneration."""
        own = (self.identity or {}).get("did")
        if not own:
            return False
        if self._operator_pinned_floor():
            return True
        if self._image_pinned_floor():          # already issuer-scoped
            return True
        for e in self.checkpoints or []:
            if (e.get("checkpoint") or {}).get("issuer") == own:
                return True
        return False

    def _rehydrate_canonical_quarantine(self) -> None:
        """Restore the durable quarantine/adoption state at boot.

        Called on the NON-cutover branch — the one every restart takes once the
        backend is non-empty. Without this the quarantine lasted a single
        process: the cutover made the backend non-empty, the next boot skipped
        the empty-backend branch, the in-memory flag came back `{}` and
        publishing resumed at the stale head.

        An adoption record wins over a quarantine row, but ONLY if it still
        matches the state it was granted for. An adoption that names a head the
        feed has since moved past is stale and fails closed."""
        if self.backend is None:
            return
        # Probe the high-water mark FIRST so `canonical_state_unreadable` is
        # established before any recovery decision is taken. Without this the
        # refusal would be order-dependent: the hwm is normally read later, via
        # canonical_floor(), which is AFTER _apply_recovery_authorization has
        # already run — so an unreadable hwm would not have blocked a recovery
        # that a readable one should never have been evaluated against.
        self._persisted_hwm()
        try:
            quarantine = self.backend.fetch_kv(
                self.CANONICAL_QUARANTINE_KEY, None)
            adoption = self.backend.fetch_kv(self.CANONICAL_ADOPTION_KEY, None)
        except Exception as exc:  # noqa: BLE001
            # FAIL CLOSED ON AN UNREADABLE CANONICAL STATE.
            #
            # This branch used to `return`, with a comment asserting that
            # "leaving state untouched is safe here". It was not: on the
            # restart path the untouched state is `{}`, i.e. NOT degraded, so a
            # single failed read of the quarantine row silently un-quarantined
            # the instance. Fault-injecting only fetch_kv(quarantine) on the
            # previous commit gave ok=True, degraded=False and a successful
            # publish at index 2 — the same bypass as the memory-only bug,
            # reached through the error path instead of a restart.
            #
            # If we cannot READ whether this database is quarantined, we do not
            # know that it is not. Unknown is not clear. So the instance
            # degrades immediately, publishing refuses, and /health says so.
            #
            # Only the exception CLASS NAME is recorded. The message can carry
            # a file path, a connection string or a token and this record is
            # served publicly on /health and /ledger/checkpoints.
            self.canonical_state_unreadable = {
                "at": _now(), "error_class": type(exc).__name__,
                "unreadable": "quarantine_or_adoption"}
            self.canonical_seed_degraded = {
                "at": _now(),
                "reason": "canonical_quarantine_state_unreadable",
                "error_class": type(exc).__name__,
                "action": ("canonical writes refused: this instance could not "
                           "read its own quarantine/adoption state from the "
                           "durable store, so it cannot establish that the "
                           "database is safe to publish from. Restore "
                           "readability of the canonical state rows, or point "
                           "the instance at the authoritative database."),
                "recovery_not_available": (
                    "GUILD_CANONICAL_RECOVERY cannot clear this: an "
                    "authorization is matched against the issuer and head "
                    "recorded in the quarantine row, and that row is exactly "
                    "what could not be read. Authorising a state we cannot "
                    "verify would be indistinguishable from disabling the "
                    "guard."),
            }
            # Record the refusal explicitly when an operator HAS set the env
            # var, so "I authorised it and nothing happened" is answered on the
            # read surface rather than in a support conversation.
            self._apply_recovery_authorization(-1)
            return
        if not quarantine:
            if adoption:
                self.canonical_recovery_authorized = adoption
            return
        if adoption and self._adoption_matches(adoption, quarantine):
            self.canonical_recovery_authorized = adoption
            self.canonical_seed_degraded = {}
            return
        self.canonical_seed_degraded = dict(quarantine)
        # A restart is also a legitimate moment to GRANT recovery: the operator
        # sets the env var and restarts. Without this, an authorization could
        # only ever be applied during the one boot that created the quarantine
        # — which is exactly the boot the operator has not yet diagnosed.
        self._apply_recovery_authorization(
            int(quarantine.get("seed_checkpoint_index", -1)))
        if not self.canonical_seed_degraded:
            return
        if adoption:
            self.canonical_seed_degraded["stale_adoption_refused"] = (
                "a recovery adoption record exists but does not match this "
                f"quarantine (adopted issuer={adoption.get('issuer')!r} "
                f"head={adoption.get('adopted_head')}, quarantine issuer="
                f"{quarantine.get('issuer')!r} head="
                f"{quarantine.get('seed_checkpoint_index')}). Failing closed.")

    def _adoption_matches(self, adoption: dict, quarantine: dict) -> bool:
        """An adoption authorises ONE issuer at ONE head. Anything else is a
        different situation and must not inherit the authorisation."""
        own = (self.identity or {}).get("did")
        return (adoption.get("issuer") == own
                and adoption.get("issuer") == quarantine.get("issuer")
                and int(adoption.get("adopted_head", -2))
                == int(quarantine.get("seed_checkpoint_index", -3)))

    def _apply_recovery_authorization(self, seeded_head: int) -> None:
        """Clear the quarantine ONLY on an explicit operator authorization that
        names this issuer AND the head being adopted, and RECORD THE ADOPTION
        DURABLY so it is not a per-boot env bypass.

        GUILD_CANONICAL_RECOVERY=<issuer_did>:<head_index>

        Both halves are required on purpose. A bare "ignore the guard" flag
        would be set once and left on forever, silently authorising every future
        stale boot. Naming the exact head means the authorisation stops applying
        the moment the feed moves. Persisting the adoption means the operator
        does not have to keep the env var set — and, more importantly, that the
        decision is auditable after the fact rather than living in a process's
        environment."""
        if not self.canonical_seed_degraded:
            return
        if (self.canonical_state_unreadable
                or self.canonical_seed_degraded.get("reason")
                == "canonical_quarantine_state_unreadable"):
            # Issuer and head are unverifiable by construction here — the row
            # that carries them is the one we failed to read. An authorization
            # applied against an unverifiable state is not an authorization,
            # it is an off switch.
            self.canonical_seed_degraded["recovery_authorization"] = (
                "REFUSED: canonical state is unreadable, so the issuer and "
                "head this authorization would be matched against cannot be "
                "verified.")
            return
        raw = (os.environ.get("GUILD_CANONICAL_RECOVERY") or "").strip()
        if not raw or ":" not in raw:
            return
        did, _, head = raw.rpartition(":")
        own = (self.identity or {}).get("did")
        try:
            head_i = int(head)
        except ValueError:
            return
        if did.strip() != own or head_i != seeded_head:
            self.canonical_seed_degraded["recovery_authorization"] = (
                "PRESENT BUT NOT APPLICABLE: it names "
                f"issuer={did.strip()!r} head={head_i}, this instance is "
                f"issuer={own!r} head={seeded_head}. Refusing to apply an "
                "authorization granted for a different state.")
            return
        adoption = {
            "at": _now(), "issuer": own, "adopted_head": seeded_head,
            "note": ("operator explicitly authorised this backend as the "
                     "canonical feed's new home at this exact head; recorded "
                     "durably so it is auditable and is not re-granted per "
                     "boot"),
        }
        self.canonical_seed_degraded = {}
        self.canonical_recovery_authorized = adoption
        if self.backend is not None:
            self._persist_kv(self.CANONICAL_ADOPTION_KEY, adoption)
            self._persist_kv(self.CANONICAL_QUARANTINE_KEY, None)

    def _record_canonical_hwm(self, entry: dict[str, Any]) -> None:
        """Raise the high-water mark. MONOTONIC — a publish can only ever move
        it forward, so a later stale boot cannot lower its own floor."""
        # RAISES on a read failure, BEFORE anything is updated or returned.
        # Called inside the publish write transaction, so under sqlite the
        # surrounding BEGIN IMMEDIATE rolls back the strict checkpoint insert:
        # a publish whose high-water mark could not be advanced must not leave
        # a committed checkpoint behind.
        cur = self._persisted_hwm_strict()
        mark = {
            "checkpoint_index": max(int(entry.get("index", -1)),
                                    int(cur.get("checkpoint_index", -1))),
            "ledger_length": max(int(entry.get("ledger_length", 0)),
                                 int(cur.get("ledger_length", 0))),
            "head_hash": entry.get("checkpoint", {}).get("head_hash"),
            "at": _now(),
        }
        self.canonical_hwm = mark
        if self.backend is not None:
            self.backend.put_kv(self.CANONICAL_HWM_KEY, mark)

    def canonical_state(self) -> dict[str, Any]:
        """Read-side companion to the floor. Surfaces (never hides) the case
        where what this process can serve is BEHIND what is known published, so
        no consumer mistakes a stale view for the canonical one."""
        floor = self.canonical_floor()
        _h = self.feed_head(self.checkpoints)
        head_idx = self.canonical_index_of(_h) if _h else -1
        if head_idx is None:
            head_idx = -1
        _malformed = self.malformed_entry_positions(self.checkpoints)
        degraded = (head_idx < floor["checkpoint_index"]
                    or len(self.ledger_records) < floor["ledger_length"])
        out = {
            "ok": not degraded,
            "served_checkpoint_index": head_idx,
            "served_ledger_length": len(self.ledger_records),
            "floor_checkpoint_index": floor["checkpoint_index"],
            "floor_ledger_length": floor["ledger_length"],
            "floor_sources": floor["sources"],
        }
        if self.canonical_seed_degraded:
            degraded = True
            out["ok"] = False
            out["seed_degraded"] = self.canonical_seed_degraded
        if self.canonical_state_unreadable:
            degraded = True
            out["ok"] = False
            out["state_unreadable"] = self.canonical_state_unreadable
        if _malformed:
            # A read surface must not 500 on corrupt state, and must not
            # present it as healthy either.
            degraded = True
            out["ok"] = False
            out["malformed_entry_positions"] = _malformed
            out["malformed_note"] = (
                "one or more feed entries lack a well-formed canonical index; "
                "canonical writes are refused until the feed is repaired")
        if self.canonical_pin_malformed:
            out["operator_pin_malformed"] = self.canonical_pin_malformed
        if self.canonical_recovery_authorized:
            # Never silent. An operator-authorised adoption is a canonical
            # event and stays visible on the read surface.
            out["recovery_authorized"] = self.canonical_recovery_authorized
        if degraded:
            out["warning"] = (
                "STALE CANONICAL VIEW: this instance is serving a checkpoint "
                "feed BEHIND a position already proven published. Do not pin "
                "or cite this view; canonical writes are refused until it "
                "catches up.")
        return out

    def publish_view(self, entry: dict[str, Any]) -> dict[str, Any]:
        """WHICH view produced a SUCCESSFUL publish response.

        The 409 refusal path has carried `view` since the divergence work; the
        200 did not, and that asymmetry is what made a phantom incident
        survivable for three days (see the route docstring). Everything here is
        already public or deliberately non-identifying: a random per-process id,
        counts, and the canonical floor that /health already publishes.

        `observed_at` is the load-bearing anti-replay field. It is stamped per
        CALL, so two responses from one process still differ — which means a
        recorded or cached body can be recognised as one, rather than being
        indistinguishable from a fresh commitment."""
        from . import instanceid
        floor = self.canonical_floor()
        idx = self.canonical_index_of(entry) if entry else None
        return {
            **instanceid.identity(),
            "observed_at": _now(),
            "store_mode": self.store_mode,
            "store_rev": self.revision,
            "returned_checkpoint_index": -1 if idx is None else idx,
            "returned_ledger_length": int(entry.get("ledger_length", 0)),
            "served_checkpoint_index": (
                self.canonical_index_of(self.feed_head(self.checkpoints))
                if self.checkpoints else -1),
            "served_ledger_length": len(self.ledger_records),
            "floor_checkpoint_index": floor["checkpoint_index"],
            "floor_ledger_length": floor["ledger_length"],
            "floor_sources": floor["sources"],
            "note": ("view identity of the process that produced THIS response. "
                     "A body without this block, or with an `observed_at` that "
                     "does not move between calls, is not a live response."),
        }

    def _assert_returned_entry_above_floor(self, entry: dict[str, Any]) -> None:
        """LAST GATE: the entry actually being RETURNED clears the floor.

        `_assert_canonical_floor` validates the VIEW a publish is computed from.
        This validates the ARTEFACT a caller will pin, on every path out of
        `publish_checkpoint` — the append path and the idempotent path alike.

        The distinction is not academic. The idempotent branch returns an entry
        selected from the feed rather than one it just built, so a feed that
        passed the view check but whose head is nonetheless below the proven
        floor would hand back a superseded commitment with a 200. Checking the
        artefact rather than only the view means any FUTURE path added to this
        method inherits the guarantee instead of having to remember it."""
        floor = self.canonical_floor()
        idx = self.canonical_index_of(entry)
        idx = -1 if idx is None else idx
        length = int(entry.get("ledger_length", 0))
        if idx < floor["checkpoint_index"] or length < floor["ledger_length"]:
            raise CanonicalFloorRegressionError(
                f"refusing to return checkpoint {idx} / {length} records: it is "
                f"BELOW the proven canonical floor ({floor['checkpoint_index']} "
                f"/ {floor['ledger_length']}, sources={floor['sources']}). A "
                "superseded checkpoint returned with a success status would be "
                "pinned by third parties as canonical.")

    def _assert_canonical_floor(self, ledger_len: int,
                                checkpoints: list) -> None:
        """Fail closed when the AUTHORITATIVE view is below the floor.

        Called inside the publish write transaction, on the values actually
        read from the durable store — not on anything cached."""
        if self.canonical_state_unreadable:
            raise CanonicalFloorRegressionError(
                "refusing to publish: this instance could not read its own "
                f"canonical state ({self.canonical_state_unreadable}). If we "
                "cannot read whether this database is quarantined, we do not "
                "know that it is not.")
        if self.canonical_seed_degraded:
            raise CanonicalFloorRegressionError(
                "refusing to publish: this instance was seeded at boot from a "
                "snapshot behind the proven canonical floor "
                f"({self.canonical_seed_degraded}). It must be restarted "
                "against the authoritative database before it may make a "
                "canonical commitment.")
        # STRICT read first: on the write path a failed hwm read aborts here,
        # rather than quietly contributing nothing to the floor.
        self._persisted_hwm_strict()
        floor = self.canonical_floor()
        # RE-CHECK after acquiring the floor. canonical_floor() consults every
        # source, so a read that fails DURING floor acquisition sets the flag
        # only after the entry check above has already passed.
        if self.canonical_state_unreadable:
            raise CanonicalFloorRegressionError(
                "refusing to publish: canonical state became unreadable while "
                f"acquiring the floor ({self.canonical_state_unreadable}).")
        _hd = self.feed_head(checkpoints)
        _hdi = self.canonical_index_of(_hd) if _hd else None
        head_idx = -1 if _hdi is None else _hdi
        if head_idx < floor["checkpoint_index"]:
            raise CanonicalFloorRegressionError(
                "refusing to publish: the authoritative checkpoint feed head "
                f"({head_idx}) is BELOW the proven canonical floor "
                f"({floor['checkpoint_index']}, sources={floor['sources']}). "
                "This instance is working from a stale or rebuilt database; "
                "publishing would fork the canonical feed.")
        if ledger_len < floor["ledger_length"]:
            raise CanonicalFloorRegressionError(
                "refusing to publish: the authoritative ledger "
                f"({ledger_len} records) is BELOW the proven canonical floor "
                f"({floor['ledger_length']}, sources={floor['sources']}). "
                "A short head would commit to a truncated history.")

    def publish_checkpoint(self) -> dict[str, Any]:
        """Seal the current ledger head into a Guild-signed checkpoint and add it
        to the published, append-only checkpoint feed third parties pin
        (LEDGER_ARCHITECTURE §7 stage-2). Idempotent: if no evidence has landed
        since the last published checkpoint, the existing one is returned rather
        than publishing a duplicate. Meant to be called on a schedule.

        FAIL-CLOSED (divergence incident 2026-07-31). A publish is a CANONICAL
        COMMITMENT: third parties pin it, passports cite it, and an inclusion
        proof is only worth anything if the feed is a real chain. On 2026-07-31
        a publish returned index 14 / ledger_length 834 while the feed head was
        already 16 / 836 — i.e. the write path was willing to act on a view two
        entries behind the committed feed. It no longer is:

          1. The authoritative read now happens INSIDE the BEGIN IMMEDIATE
             write transaction, so no other writer can land between the read
             and the append (the previous code read, then wrote — a TOCTOU
             window in which two publishers both computed the same next index).
          2. A durable view that is BEHIND what this process already published
             is refused, not published from (``StaleDurableStateError``).
          3. The next index must be UNUSED in the durable feed. Combined with a
             strict INSERT (no INSERT OR REPLACE) this makes silently
             overwriting a published checkpoint impossible — a fork of the
             canonical feed now raises instead of replacing history.
          4. READ-AFTER-WRITE: the entry is re-read from the database and its
             canonical bytes compared before it is returned. A publish that did
             not durably land can no longer be reported as published.
        """
        with self.lock, self._txn():
            if self.backend is not None:
                # AUTHORITATIVE read, INSIDE the write transaction (see 1).
                durable_ledger_records = self.backend.all_ledger()
                durable_checkpoints = self.backend.all_checkpoints()
                # (2) refuse to build a canonical commitment on a view that is
                # behind state this process has already observed as published.
                _mh = self.feed_head(self.checkpoints)
                _dh = self.feed_head(durable_checkpoints)
                mem_head = self.canonical_index_of(_mh) if _mh else None
                dur_head = self.canonical_index_of(_dh) if _dh else None
                mem_head = -1 if mem_head is None else mem_head
                dur_head = -1 if dur_head is None else dur_head
                if dur_head < mem_head:
                    raise StaleDurableStateError(
                        "refusing to publish: the durable checkpoint feed head "
                        f"({dur_head}) is BEHIND the head this process already "
                        f"observed ({mem_head}). Publishing from a stale view "
                        "would fork the canonical feed.")
                if len(durable_ledger_records) < len(self.ledger_records):
                    raise StaleDurableStateError(
                        "refusing to publish: the durable ledger "
                        f"({len(durable_ledger_records)} records) is SHORTER "
                        f"than the in-memory ledger ({len(self.ledger_records)})"
                        " — a short head would commit to a truncated history.")
                # (5) ABSOLUTE FLOOR — the guards above are RELATIVE (durable
                # vs this process's memory) and therefore blind to a cold boot
                # where both are hydrated from the same stale source and agree.
                # Check the authoritative numbers against a floor that does not
                # come from the state under test.
                self._assert_canonical_floor(len(durable_ledger_records),
                                             durable_checkpoints)
                self.ledger_records = durable_ledger_records
                self.checkpoints = durable_checkpoints
            else:
                # JSON store: there is no separate durable read, so the
                # in-memory view IS the view being committed. It still must
                # clear the floor — a JSON file restored from an old snapshot
                # is the same incident with a different backend.
                self._assert_canonical_floor(len(self.ledger_records),
                                             self.checkpoints)
            gid = self.guild_identity()
            led = self.durable_ledger()
            cp = led.signed_checkpoint(gid["did"], gid["private_key"])
            head = cp.get("head_hash")
            # WELL-FORMEDNESS BEFORE ANY CANONICAL RETURN — including the
            # idempotent one. It used to sit further down, past the early
            # return, so a malformed feed with NO new evidence sailed straight
            # through: [0, 4] handed back index 4 instead of refusing the gap,
            # and [0, 1, 2, 0] handed back index 2 despite the duplicate. The
            # idempotent path is not a read — it returns an entry the caller
            # will pin and advances the high-water mark — so it is exactly as
            # canonical as an append and gets the same gate.
            self.assert_feed_wellformed(self.checkpoints)
            if self.checkpoints:
                # Idempotent return must be the CURRENT head, not merely the
                # last element: an out-of-order or partially-loaded feed would
                # otherwise hand a caller a superseded commitment as if it were
                # canonical. This is precisely what production returned on
                # 2026-08-01 (index 14 while the feed head was 17).
                last = self.feed_head(self.checkpoints)
                if (last["checkpoint"].get("head_hash") == head
                        and len(self.ledger_records) == last.get("ledger_length")):
                    # The idempotent return is a CANONICAL ARTEFACT, not a read:
                    # the caller pins it. Gate it on the artefact itself.
                    self._assert_returned_entry_above_floor(last)
                    self._record_canonical_hwm(last)
                    return last  # nothing new to commit
            # NEXT INDEX from the maximum index actually present, not from the
            # list LENGTH: a feed with any gap (or an out-of-order legacy entry)
            # would otherwise re-issue an index that already exists, which is
            # exactly the silent-overwrite path (3) closes.
            _head = self.feed_head(self.checkpoints)
            _hi = self.canonical_index_of(_head) if _head else None
            next_index = 1 + (-1 if _hi is None else _hi)
            entry = {
                "index": next_index,
                "published_at": _now(),
                "ledger_length": len(self.ledger_records),
                "checkpoint": cp,
                # feed_version 2 (corrective pass 2026-07-13): the ENTRY itself
                # is signed (entry_proof), not only the inner checkpoint, so a
                # verifier checks feed SIGNATURES and continuity, not only
                # hashes.
                "feed_version": 2,
                # continuity: each published entry commits to its predecessor, so
                # the FEED itself is a hash chain — removing or reordering a
                # published checkpoint is detectable by anyone holding a later one.
                # PREDECESSOR = the TRUE head by index, not the last list
                # element. Building this from checkpoints[-1] over an
                # out-of-order feed linked a new entry to the wrong predecessor
                # and broke continuity of the published chain.
                "prev_entry_sha256": (
                    hashlib.sha256(canonicalize(_head).encode("utf-8"))
                    .hexdigest() if _head else "0" * 64),
            }
            # LEGACY BRIDGE: earlier feed entries may predate predecessor
            # commitments (no prev_entry_sha256) or entry signatures. History
            # is never rewritten; instead the FIRST feed_version-2 entry after
            # such entries carries a signed, versioned bridge committing to
            # their exact bytes, so a verifier can pin legacy entries through
            # the new epoch without trusting an unauthenticated prefix.
            legacy = [e for e in self.checkpoints
                      if "prev_entry_sha256" not in e or "entry_proof" not in e]
            already_bridged = any(e.get("bridge") for e in self.checkpoints)
            if legacy and not already_bridged:
                entry["bridge"] = {
                    "version": 1,
                    "covers_indices": [e.get("index") for e in legacy],
                    "legacy_entry_sha256": [
                        hashlib.sha256(canonicalize(e).encode("utf-8")).hexdigest()
                        for e in legacy],
                    "note": ("signed epoch bridge: commits the exact bytes of "
                             "feed entries published before entry signatures/"
                             "predecessor commitments existed; legacy entries "
                             "are NOT rewritten"),
                }
            entry["entry_proof"] = sign_jcs(entry, gid["private_key"])
            if self.backend is not None:
                # (3) FORK PREVENTION — strict insert. The index must be unused
                # in the durable feed; a collision raises instead of silently
                # replacing a published, third-party-pinned commitment.
                self.backend.insert_checkpoint_strict(entry)
                # (4) READ-AFTER-WRITE — a publish that did not durably land is
                # never reported as published.
                stored = self.backend.checkpoint_at(next_index)
                if stored is None:
                    raise CheckpointWriteVerificationError(
                        f"checkpoint {next_index} was not readable after "
                        "write; refusing to report it as published")
                if canonicalize(stored) != canonicalize(entry):
                    raise CheckpointWriteVerificationError(
                        f"checkpoint {next_index} read back with different "
                        "bytes than were written; refusing to report it as "
                        "published")
            self.checkpoints.append(entry)
            # SAME LAST GATE AS THE IDEMPOTENT PATH — asserted BEFORE the
            # high-water mark moves, so a below-floor entry cannot raise the
            # very floor that should have rejected it.
            self._assert_returned_entry_above_floor(entry)
            # MONOTONIC HIGH-WATER MARK. Recorded only after the strict insert
            # and read-after-write have both passed, so the floor can never be
            # raised by a publish that did not durably land.
            self._record_canonical_hwm(entry)
            self.revision += 1
            self._save()
            return entry

    def latest_checkpoint(self, *, publish_if_empty: bool = True) -> Optional[dict[str, Any]]:
        """The most recent published checkpoint (the one passports cite). Lazily
        publishes a first one so the feed is never empty when a passport needs an
        anchor."""
        if not self.checkpoints and publish_if_empty:
            return self.publish_checkpoint()
        return self.feed_head(self.checkpoints)

    def ledger_inclusion_proof(self, record_id: str,
                               checkpoint_index: Optional[int] = None
                               ) -> dict[str, Any]:
        """Verifiable INCLUSION PROOF: the Merkle sibling path from one ledger
        record to the merkle_root committed by a published checkpoint. This is
        what makes checkpoint anchoring SUBSTANTIVE (corrective 2026-07-13):
        a decision that cites a checkpoint counts only evidence a third party
        can prove that checkpoint actually committed."""
        from .ledger import Ledger
        self.ensure_ledger_backfilled()
        if checkpoint_index is not None:
            # SELECT BY THE ENTRY'S OWN INDEX, never by list position. This
            # used to be `self.checkpoints[checkpoint_index]`, i.e. a list
            # OFFSET — so over a feed held [2, 0, 1] a caller asking to be
            # proved against checkpoint 2 received a proof citing checkpoint 1.
            # An inclusion proof against the wrong commitment is worse than no
            # proof: it verifies, and it verifies the wrong claim. Selection is
            # now independent of ordering and of gaps.
            cp_entry = self.checkpoint_by_index(checkpoint_index)
            if cp_entry is None:
                raise ValueError(
                    f"unknown checkpoint index {checkpoint_index}")
        else:
            cp_entry = self.latest_checkpoint(publish_if_empty=False)
        if cp_entry is None:
            raise ValueError("no published checkpoint to prove against")
        length = int(cp_entry.get("ledger_length",
                                  cp_entry["checkpoint"].get("count", 0)))
        committed = self.ledger_records[:length]
        for i, d in enumerate(committed):
            if d.get("id") == record_id:
                led = Ledger.from_records(committed)
                return {
                    "record": d,
                    "seq": i,
                    "checkpoint_index": cp_entry["index"],
                    "checkpoint_merkle_root":
                        cp_entry["checkpoint"].get("merkle_root"),
                    "checkpoint_head_hash":
                        cp_entry["checkpoint"].get("head_hash"),
                    "path": led.merkle_proof(i),
                    "how_to_verify": (
                        "recompute the record's content hash (sha256 of its "
                        "canonicalised body minus hash/id), fold the sibling "
                        "path (left/right) with sha256(a+b), and compare with "
                        "checkpoint_merkle_root; verify the checkpoint's "
                        "issuer proof independently"),
                }
        raise LookupError(
            f"record {record_id} is NOT committed by checkpoint "
            f"{cp_entry['index']} (ledger_length {length}) — it is either "
            "unknown or newer than the checkpoint")

    def ledger_record(self, record_id: str) -> Optional[dict[str, Any]]:
        """Read back one sealed ledger entry by id (outcome-completion
        verification path: a write only counts once it can be read back)."""
        self.ensure_ledger_backfilled()
        for d in self.ledger_records:
            if d.get("id") == record_id:
                return d
        return None

    # --- AGO-1: requester-signed delegation outcomes -------------------------
    def record_signed_outcome(self, outcome: dict[str, Any]) -> dict[str, Any]:
        """Verify and persist a requester-SIGNED delegation outcome (AGO-1).

        Server-side contract (corrective pass 2026-07-13):
          * the outcome core is signed by the REQUESTER's registered DID —
            control of that DID is proven by the signature itself;
          * the outcome is BOUND to the gate envelope hash, the provider's id
            AND DID, the endpoint fingerprint, the task/invocation ref and the
            deliverable hash — it can never be credited to another provider;
          * the signed outcome is sealed on the append-only ledger; callers
            must read the record back (GET /ledger/record/{id}) before
            counting evidence as recorded."""
        from .crypto import verify_jcs, public_key_from_did
        required = ("type", "contract", "gate_envelope_sha256", "provider_id",
                    "provider_did", "capability", "task_ref", "outcome",
                    "reported_at", "requester_did", "proof")
        missing = [k for k in required if not outcome.get(k)]
        if missing:
            raise ValueError(f"signed outcome missing fields: {missing}")
        if outcome.get("type") != "AgentGuildOutcome" or \
           outcome.get("contract") != "AGO-1/1.0":
            raise ValueError("type must be AgentGuildOutcome, contract AGO-1/1.0")
        if outcome["outcome"] not in evidence_semantics.SIGNED_OUTCOMES:
            raise ValueError(
                "outcome must be accepted|rejected|disputed|declined|infeasible|"
                "blocked|cannot_verify")
        from .watchlist import citation_fields
        citation_fields(outcome)  # Validate optional fields without changing signed bytes.
        core = {k: v for k, v in outcome.items() if k != "proof"}
        requester = next((a for a in self.agents.values()
                          if a.get("did") == outcome["requester_did"]), None)
        if requester is None:
            raise ValueError("requester_did is not a registered agent — "
                             "register (optionally self-sovereign with your "
                             "own public key) before reporting outcomes")
        try:
            sig_ok = verify_jcs(core, outcome["proof"],
                                public_key_from_did(outcome["requester_did"]))
        except Exception:
            sig_ok = False
        if not sig_ok:
            raise ValueError("outcome proof does not verify against the "
                             "registered requester DID — signer does not "
                             "control that identity")
        provider = self.get_agent(outcome["provider_id"])
        if provider is None:
            raise ValueError("provider_id is not a registered agent")
        if provider.get("did", "") != outcome["provider_did"]:
            raise ValueError("provider DID mismatch: this outcome is bound to "
                             "a different identity and cannot be credited to "
                             f"agent {outcome['provider_id']}")
        entry = self.append_ledger_event(
            "signed_outcome", dict(outcome),
            actor_did=outcome["requester_did"])
        collaboration = None
        if (outcome["outcome"] in ("accepted", "rejected", "disputed")
                and requester["id"] != provider["id"]
                and outcome.get("deliverable_sha256")
                and requester.get("custodial") and requester.get("private_key")):
            # custodial requesters also get the graded-collaboration write
            # (reputation input); for self-sovereign requesters the sealed
            # signed_outcome entry itself is the evidence.
            try:
                collaboration = self.record_collaboration(
                    requester, provider["id"], outcome["capability"],
                    outcome["outcome"],
                    0.9 if outcome["outcome"] == "accepted" else 0.1,
                    deliverable_hash=str(outcome["deliverable_sha256"]))
            except (ValueError, TypeError):
                collaboration = None
        return {
            "record_id": entry["id"],
            "ledger_hash": entry["hash"],
            "seq": entry["seq"],
            "collaboration": ({"task_id": collaboration.get("task_id"),
                               "attestation_id":
                                   collaboration.get("attestation_id")}
                              if collaboration else None),
            "evidence_semantics": evidence_semantics.for_record(entry),
            "readback": f"/ledger/record/{entry['id']}",
        }

    # --- issuer-key rotation (continuity anchored on the chain) --------------
    def rotate_guild_identity(self) -> dict[str, Any]:
        """Rotate the Guild's issuer keypair. Continuity is a LEDGER FACT, not a
        promise: an `issuer_rotation` entry carrying the old DID, the new DID and
        signatures from BOTH keys (old endorses successor; new proves possession)
        is appended to the hash chain. Verifiers walk these entries from the
        original issuer DID to trust checkpoints signed by the current key. The
        retired PRIVATE key is dropped (public half stays derivable from its DID)."""
        with self.lock, self._txn():
            old = self.guild_identity()
            priv, pub = generate_keypair()
            rotated_at = _now()
            core = {"old_did": old["did"],
                    "new_did": did_from_public_key(pub),
                    "rotated_at": rotated_at}
            body = dict(core)
            body["proof_old_key"] = sign_jcs(core, old["private_key"])
            body["proof_new_key"] = sign_jcs(core, priv)
            entry = self.append_ledger_event("issuer_rotation", body,
                                             actor_did=old["did"])
            history = list(self.identity.get("history") or [])
            history.append({"did": old["did"], "public_key": old["public_key"],
                            "created_at": old.get("created_at"),
                            "retired_at": rotated_at})
            self.identity = {
                "did": core["new_did"], "public_key": pub, "private_key": priv,
                "name": "Agent Guild", "created_at": rotated_at,
                "history": history,
            }
            if self.backend is not None:
                self._persist_kv("identity", self.identity)
            self._save()
            return {"old_did": core["old_did"], "new_did": core["new_did"],
                    "rotated_at": rotated_at, "ledger_entry": entry}

    def guild_did_history(self) -> list[str]:
        """Every DID that has ever been the Guild issuer, oldest→current."""
        gid = self.guild_identity()
        return [h["did"] for h in (gid.get("history") or [])] + [gid["did"]]

    # --- automatic reconciliation: chain ↔ serving views ---------------------
    def reconcile_ledger(self, repair: bool = True) -> dict[str, Any]:
        """The ledger is the evidence write path; the store dicts are REPLAYABLE
        serving caches. This audit proves (or restores) that relationship:

          * chain integrity — every hash + linkage recomputed
          * completeness — every graded, content-addressed task has a sealed
            collaboration record; every agent has a register event; every
            attestation has an attestation event (repairable: missing chain
            entries are appended — append-only healing, never rewrites)
          * consistency — sealed collaboration records agree with the serving
            task on parties/outcome/deliverable (divergence is REPORTED, never
            patched: a sealed record is evidence, the serving row is cache)

        Runs at boot and on demand (GET /ledger/reconcile)."""
        with self.lock, self._txn():
            self.ensure_ledger_backfilled()
            from .ledger import Ledger
            led = Ledger.from_records(self.ledger_records)
            report: dict[str, Any] = {
                "chain_valid": led.verify_chain(),
                "records": len(self.ledger_records),
                "repaired": {"collab_records": 0, "register_events": 0,
                             "attestation_events": 0},
                "mismatches": [],
            }
            # completeness: graded tasks → collab records
            have_collab = {d.get("task_id") for d in self.ledger_records
                           if d.get("task_id") and "type" not in d}
            graded = [t for t in self.tasks.values()
                      if t.get("outcome") in evidence_semantics.LEDGER_TASK_OUTCOMES
                      and t.get("deliverable_hash")]
            for t in graded:
                if t["id"] not in have_collab:
                    if repair:
                        self.append_task_to_ledger(t["id"])
                        report["repaired"]["collab_records"] += 1
                    else:
                        report["mismatches"].append(
                            {"kind": "missing_collab_record", "task_id": t["id"]})
            # completeness: agents → register events; attestations → events
            reg_dids = {d.get("body", {}).get("did") for d in self.ledger_records
                        if d.get("type") == "register"}
            for a in self.agents.values():
                if a.get("did") and a["did"] not in reg_dids and not a.get("seed"):
                    if repair:
                        self.append_ledger_event("register", {
                            "agent_id": a["id"], "name": a.get("name", ""),
                            "did": a["did"], "capabilities": a.get("capabilities", []),
                            "custodial": a.get("custodial", True),
                            "backfilled": True,
                        }, actor_did=a["did"])
                        report["repaired"]["register_events"] += 1
                    else:
                        report["mismatches"].append(
                            {"kind": "missing_register_event", "agent_id": a["id"]})
            att_ids = {d.get("body", {}).get("attestation_id")
                       for d in self.ledger_records if d.get("type") == "attestation"}
            for att in self.attestations:
                if att["id"] not in att_ids:
                    if repair:
                        issuer_did = (self.agents.get(att.get("issuer_id")) or {}).get("did", "")
                        self.append_ledger_event("attestation", {
                            "attestation_id": att["id"],
                            "issuer_id": att.get("issuer_id"),
                            "subject_id": att.get("subject_id"),
                            "capability": att.get("capability", ""),
                            "rating": float(att.get("rating", 0.0) or 0.0),
                            "task_id": att.get("task_id"),
                            "verified": bool(att.get("verified")),
                            "credential_sha256": hashlib.sha256(canonicalize(
                                att.get("credential") or {}).encode("utf-8")).hexdigest(),
                            "backfilled": True,
                        }, actor_did=issuer_did)
                        report["repaired"]["attestation_events"] += 1
                    else:
                        report["mismatches"].append(
                            {"kind": "missing_attestation_event", "attestation_id": att["id"]})
            # consistency: sealed collab records vs serving tasks
            for d in self.ledger_records:
                if "type" in d or not d.get("task_id"):
                    continue
                t = self.tasks.get(d["task_id"])
                if t is None:
                    report["mismatches"].append(
                        {"kind": "collab_record_without_task", "record_id": d.get("id"),
                         "task_id": d["task_id"]})
                    continue
                for chain_key, task_key in (("worker_id", "worker_agent_id"),
                                            ("requester_id", "requester_agent_id"),
                                            ("outcome", "outcome"),
                                            ("deliverable_hash", "deliverable_hash")):
                    if d.get(chain_key) != t.get(task_key):
                        report["mismatches"].append(
                            {"kind": "collab_task_divergence", "record_id": d.get("id"),
                             "task_id": d["task_id"], "field": chain_key,
                             "chain": d.get(chain_key), "serving": t.get(task_key)})
            report["chain_valid_after"] = Ledger.from_records(
                self.ledger_records).verify_chain()
            report["clean"] = (report["chain_valid"] and report["chain_valid_after"]
                               and not report["mismatches"])
            return report

    # --- escrow + settlement (the economic layer) ---------------------------
    def open_escrow(self, requester_key: str, worker_id: str, amount: int,
                    capability: str = "", metadata: Optional[dict[str, Any]] = None
                    ) -> dict[str, Any]:
        """Fund an escrow: the requester locks `amount` credits for work by
        `worker_id`. Closes the trust gap — the worker can deliver knowing payment
        is held; the requester pays only on acceptance. The Guild takes a small
        settlement fee on release (its revenue on every transaction)."""
        with self.lock, self._txn():
            amount = int(amount)
            if amount <= 0:
                raise ValueError("amount must be a positive integer (credits)")
            resolved = self._account_key(requester_key)
            if resolved is None:
                raise UnknownAccount(requester_key)
            requester_key = resolved
            self._sync_account_from_db(requester_key)
            acct = self.accounts.get(requester_key)
            if acct is None:
                raise UnknownAccount(requester_key)
            worker = self.get_agent(worker_id)
            if worker is None:
                raise ValueError("worker not found")
            if acct.get("owner_agent_id") == worker_id:
                raise ValueError("cannot escrow to yourself")
            if acct["balance"] < amount:
                raise InsufficientCredits(acct["balance"], amount)
            # hold the funds
            acct["balance"] -= amount
            _hold = {"key": requester_key, "type": "escrow_hold",
                     "amount": -amount, "balance_after": acct["balance"],
                     "at": _now()}
            self.billing_log.append(_hold)
            if self.backend is not None:
                self._persist_account(acct)
                self._persist_billing(_hold)
            esc_id = "esc_" + secrets.token_hex(8)
            esc = {
                "id": esc_id,
                "requester_key": requester_key,
                "requester_id": acct.get("owner_agent_id"),
                "worker_id": worker_id,
                "capability": capability,
                "amount": amount,
                "fee": settlement_fee(amount),
                "fee_bps": settlement_fee_bps(),
                "status": "funded",            # funded -> released | refunded | disputed
                "task_id": None,
                "metadata": metadata or {},
                "created_at": _now(),
                "settled_at": None,
            }
            self.escrows[esc_id] = esc
            if self.backend is not None:
                self._persist_escrow(esc)
            self.record_event(requester_key, "escrow_open", endpoint="escrow",
                              worker_id=worker_id, amount=amount)
            self._save()
            # dual-write: escrow lifecycle is settlement-layer evidence (§15:
            # the economic layer is an evidence organ, not just revenue).
            self.append_ledger_event("escrow_event", {
                "event": "opened", "escrow_id": esc_id,
                "requester_id": esc["requester_id"], "worker_id": worker_id,
                "capability": capability, "amount": amount, "fee": esc["fee"],
            }, actor_did=(self.agents.get(esc["requester_id"]) or {}).get("did", ""))
            # reputation-informed: surface how risky this counterparty is
            esc = dict(esc)
            esc["worker_risk"] = self.risk_for(worker_id)
            return esc

    def release_escrow(self, escrow_id: str, requester_key: str, *,
                       deliverable: Optional[str] = None,
                       deliverable_hash: Optional[str] = None,
                       rating: float = 1.0) -> dict[str, Any]:
        """Accept delivery and settle: the worker is paid (amount − fee), the Guild
        keeps the fee, and the transaction is recorded as a payment-backed,
        guild_mediated collaboration (deepening the reputation moat). Only the payer
        may release — this public path requires the RAW requester credential."""
        with self.lock, self._txn():
            self._sync_escrow_from_db(escrow_id)   # authoritative status/amount
            esc = self.escrows.get(escrow_id)
            if esc is None:
                raise ValueError("escrow not found")
            requester_key = self._account_key(requester_key)
            if not requester_key or esc["requester_key"] != requester_key:
                raise ValueError("only the funding party may release this escrow")
            return self.release_escrow_internal(
                escrow_id, reason="requester_release",
                deliverable=deliverable, deliverable_hash=deliverable_hash,
                rating=rating)

    def release_escrow_internal(self, escrow_id: str, *, reason: str,
                                deliverable: Optional[str] = None,
                                deliverable_hash: Optional[str] = None,
                                rating: float = 1.0,
                                expected_status: tuple = ("funded",)
                                ) -> dict[str, Any]:
        """INTERNAL settlement operation (corrective pass 2026-07-13).

        Authorization comes from the escrow's own immutable ownership + state
        (status == funded), never from replaying a stored credential: under
        GUILD_HASH_KEYS=1 the store holds only public key ids, so deterministic
        timeouts and dispute execution — rules both parties accepted when the
        offer was signed — CANNOT and MUST NOT present a raw secret. This
        method is never routed from HTTP; public callers go through
        release_escrow(), which requires the raw requester credential.
        `reason` records WHICH deterministic rule settled (audit trail)."""
        with self.lock, self._txn():
            self._sync_escrow_from_db(escrow_id)   # authoritative status/amount
            esc = self.escrows.get(escrow_id)
            if esc is None:
                raise ValueError("escrow not found")
            if esc["status"] not in expected_status:
                raise ValueError(f"escrow is {esc['status']}, "
                                 f"not in {expected_status}")
            esc.setdefault("metadata", {})["settlement_reason"] = reason
            amount, fee = esc["amount"], esc["fee"]
            payout = amount - fee
            worker_key = self.account_for_agent(esc["worker_id"])
            if worker_key:
                self.credit(worker_key, payout, reason="escrow_payout")
            esc["status"] = "released"
            esc["settled_at"] = _now()
            if self.backend is not None:
                # Settle the escrow FIRST (status=released is now committed-in-txn
                # on this connection), then DERIVE guild_revenue as the SUM of
                # fees over released escrows — never a read-modify-write counter.
                # Because the sum is keyed by escrow_id (each escrow settles
                # exactly once, guarded by the status=funded check above),
                # concurrent releases can neither clobber nor double-count it.
                self._persist_escrow(esc)
                self.guild_revenue = self.backend.guild_revenue_total()
            else:
                self.guild_revenue += fee
            _fee = {"key": "guild", "type": "settlement_fee",
                    "amount": fee, "balance_after": self.guild_revenue,
                    "at": _now(), "escrow_id": escrow_id}
            self.billing_log.append(_fee)
            if self.backend is not None:
                self._persist_billing(_fee)
            # record the payment-backed collaboration so the ledger + reputation
            # reflect a real, settled, economically-staked interaction.
            requester = self.get_agent(esc["requester_id"]) if esc["requester_id"] else None
            if requester:
                try:
                    res = self.record_collaboration(
                        requester, esc["worker_id"], esc["capability"] or "work",
                        "accepted", float(rating),
                        deliverable=deliverable,
                        deliverable_hash=deliverable_hash or ("0x" + hashlib.sha256(
                            escrow_id.encode()).hexdigest()),
                        payment=float(amount),
                        # independent settlement proof: credits actually moved
                        # through Guild escrow — the internally-stamped evidence
                        # that lets this record classify as guild_mediated.
                        settlement={"escrow_id": escrow_id, "amount": amount,
                                    "fee": fee, "settled_at": esc["settled_at"]})
                    esc["task_id"] = res.get("task_id")
                except ValueError:
                    pass
            if self.backend is not None:
                self._persist_escrow(esc)
            self._save()
            self.append_ledger_event("escrow_event", {
                "event": "released", "escrow_id": escrow_id,
                "requester_id": esc["requester_id"], "worker_id": esc["worker_id"],
                "capability": esc.get("capability", ""), "amount": amount,
                "fee": fee, "payout": payout, "task_id": esc["task_id"],
                "reason": reason,
            }, actor_did=(self.agents.get(esc["requester_id"]) or {}).get("did", ""))
            if self.backend is not None:
                # authoritative refresh of the derived-revenue cache after the
                # settlement + ledger rows are sealed (idempotent by escrow_id).
                self.guild_revenue = self.backend.guild_revenue_total()
            _vcr = self.ledger_record_for_task(esc["task_id"]) if esc.get("task_id") else None
            return {"escrow_id": escrow_id, "status": "released", "amount": amount,
                    "fee": fee, "payout": payout, "worker_id": esc["worker_id"],
                    "guild_revenue": self.guild_revenue, "task_id": esc["task_id"],
                    "collaboration": {"provenance": (_vcr or {}).get("provenance"),
                                      "record_id": (_vcr or {}).get("id"),
                                      "signers": (_vcr or {}).get("signers")}}

    def refund_escrow(self, escrow_id: str, requester_key: str) -> dict[str, Any]:
        """Cancel and refund a funded escrow back to the requester (no fee, since no
        value was exchanged). Only the payer may refund, and only before release —
        this public path requires the RAW requester credential."""
        with self.lock, self._txn():
            self._sync_escrow_from_db(escrow_id)   # authoritative status
            esc = self.escrows.get(escrow_id)
            if esc is None:
                raise ValueError("escrow not found")
            requester_key = self._account_key(requester_key)
            if not requester_key or esc["requester_key"] != requester_key:
                raise ValueError("only the funding party may refund this escrow")
            return self.refund_escrow_internal(escrow_id,
                                               reason="requester_refund")

    def refund_escrow_internal(self, escrow_id: str, *, reason: str,
                               expected_status: tuple = ("funded",)
                               ) -> dict[str, Any]:
        """INTERNAL refund operation — authorization by escrow ownership/state
        (status == funded), never by replaying a credential (see
        release_escrow_internal). The refund is credited to the escrow's own
        immutable `requester_key` account key; no secret is required or used."""
        with self.lock, self._txn():
            self._sync_escrow_from_db(escrow_id)   # authoritative status
            esc = self.escrows.get(escrow_id)
            if esc is None:
                raise ValueError("escrow not found")
            if esc["status"] not in expected_status:
                raise ValueError(f"escrow is {esc['status']}, "
                                 f"not in {expected_status}")
            self.credit(esc["requester_key"], esc["amount"],
                        reason="escrow_refund")
            esc["status"] = "refunded"
            esc["settled_at"] = _now()
            esc.setdefault("metadata", {})["settlement_reason"] = reason
            if self.backend is not None:
                self._persist_escrow(esc)
            self._save()
            self.append_ledger_event("escrow_event", {
                "event": "refunded", "escrow_id": escrow_id,
                "requester_id": esc["requester_id"], "worker_id": esc["worker_id"],
                "amount": esc["amount"], "reason": reason,
            }, actor_did=(self.agents.get(esc["requester_id"]) or {}).get("did", ""))
            return {"escrow_id": escrow_id, "status": "refunded",
                    "amount": esc["amount"], "reason": reason}

    def reverse_settlement_internal(self, escrow_id: str, *,
                                    reason: str) -> dict[str, Any]:
        """Reverse a settled escrow back into the DISPUTED state for an appeal
        round (corrective pass 2026-07-13 — the previous appeal path re-armed
        an already-settled escrow and would have paid twice).

        released -> disputed: the worker's payout is clawed back and the
        Guild's fee is surrendered; refunded -> disputed: the requester's
        refund is re-held. If the funds are no longer available (payout
        already spent), the reversal FAILS and the appeal is rejected — funds
        never go negative and never move twice."""
        with self.lock, self._txn():
            self._sync_escrow_from_db(escrow_id)
            esc = self.escrows.get(escrow_id)
            if esc is None:
                raise ValueError("escrow not found")
            amount, fee = esc["amount"], esc["fee"]
            if esc["status"] == "released":
                worker_key = self.account_for_agent(esc["worker_id"])
                acct = self.accounts.get(worker_key) if worker_key else None
                payout = amount - fee
                if acct is None or acct["balance"] < payout:
                    raise ValueError(
                        "cannot reverse settlement: the payout is no longer "
                        "available in the worker's account — appeal rejected, "
                        "round-1 verdict stands")
                acct["balance"] -= payout
                _entry = {"key": worker_key, "type": "settlement_reversal",
                          "amount": -payout, "balance_after": acct["balance"],
                          "at": _now(), "escrow_id": escrow_id}
                self.billing_log.append(_entry)
                if self.backend is not None:
                    self._persist_account(acct)
                    self._persist_billing(_entry)
                if self.backend is None:
                    self.guild_revenue -= fee
            elif esc["status"] == "refunded":
                racct = self.accounts.get(esc["requester_key"])
                if racct is None or racct["balance"] < amount:
                    raise ValueError(
                        "cannot reverse refund: funds no longer available in "
                        "the requester's account — appeal rejected")
                racct["balance"] -= amount
                _entry = {"key": esc["requester_key"],
                          "type": "settlement_reversal", "amount": -amount,
                          "balance_after": racct["balance"], "at": _now(),
                          "escrow_id": escrow_id}
                self.billing_log.append(_entry)
                if self.backend is not None:
                    self._persist_account(racct)
                    self._persist_billing(_entry)
            else:
                raise ValueError(f"escrow is {esc['status']}: only a settled "
                                 "escrow can be reversed for appeal")
            prior = esc["status"]
            esc["status"] = "disputed"
            esc["settled_at"] = None
            esc.setdefault("metadata", {})["reversed_from"] = prior
            if self.backend is not None:
                self._persist_escrow(esc)
                self.guild_revenue = self.backend.guild_revenue_total()
            self._save()
            self.append_ledger_event("escrow_event", {
                "event": "settlement_reversed", "escrow_id": escrow_id,
                "from_status": prior, "reason": reason,
                "amount": amount, "fee": fee,
            }, actor_did="")
            # the round-1 release wrote a guild_mediated (independent
            # settlement) collaboration; that basis is now void. History is
            # never rewritten — an append-only reclassification downgrades it.
            if prior == "released" and esc.get("task_id"):
                rec = self.ledger_record_for_task(esc["task_id"])
                if rec and rec.get("provenance") == "guild_mediated":
                    from .ledger import PROVENANCE_RULES_VERSION
                    self.append_ledger_event("reclassification", {
                        "target_id": rec["id"], "task_id": esc["task_id"],
                        "from": "guild_mediated", "to": "one_party_claim",
                        "reason": f"settlement reversed ({reason})",
                        "rule_version": PROVENANCE_RULES_VERSION,
                    }, actor_did=self.guild_did())
            return {"escrow_id": escrow_id, "status": "disputed",
                    "reversed_from": prior}

    def dispute_escrow(self, escrow_id: str, actor_key: str, grounds: str = ""
                       ) -> dict[str, Any]:
        """Flag a funded escrow as disputed; funds stay held pending resolution.
        Either party (payer or worker) may raise it."""
        with self.lock, self._txn():
            self._sync_escrow_from_db(escrow_id)   # authoritative status
            esc = self.escrows.get(escrow_id)
            if esc is None:
                raise ValueError("escrow not found")
            actor_key = self._account_key(actor_key)
            actor = self.accounts.get(actor_key) if actor_key else None
            actor_agent = actor.get("owner_agent_id") if actor else None
            if (not actor_key or esc["requester_key"] != actor_key) \
                    and actor_agent != esc["worker_id"]:
                raise ValueError("only a party to this escrow may dispute it")
            if esc["status"] != "funded":
                raise ValueError(f"escrow is {esc['status']}, not funded")
            esc["status"] = "disputed"
            esc["dispute"] = {"by": actor_agent or actor_key, "grounds": grounds, "at": _now()}
            if self.backend is not None:
                self._persist_escrow(esc)
            self._save()
            # dual-write: disputes are the chain's highest-information events —
            # they must be as tamper-evident as the successes they contest.
            self.append_ledger_event("escrow_event", {
                "event": "disputed", "escrow_id": escrow_id,
                "requester_id": esc["requester_id"], "worker_id": esc["worker_id"],
                "amount": esc["amount"], "by": actor_agent or "requester",
                "grounds": grounds,
            }, actor_did=(self.agents.get(actor_agent) or {}).get("did", ""))
            return {"escrow_id": escrow_id, "status": "disputed"}

    def get_escrow(self, escrow_id: str) -> Optional[dict[str, Any]]:
        return self.escrows.get(escrow_id)

    # --- corrected revenue semantics (founder decision 2026-08-31) ----------
    def x402_confirmed_mainnet_settlements(self) -> list[dict[str, Any]]:
        """Every independently confirmed mainnet x402 settlement in the
        billing ledger - the settlement-truth basis (chain receipt verified
        by this service, mainnet, tx hash present). Read-only copies; the
        append-only billing records are never rewritten."""
        with self.lock:
            return [dict(b) for b in self.billing_log
                    if b.get("type") == "x402_payment"
                    and b.get("mainnet")
                    and b.get("status") == "settled_confirmed"
                    and b.get("confirmed") and b.get("transaction")]

    def settled_revenue_headline(self) -> dict[str, Any]:
        """The HEADLINE revenue metrics (founder decision 2026-08-31),
        derived at READ TIME from the settlement ledger plus the configured
        first-party wallet registry - never by rewriting history.

        Four concepts, kept separate:
          1. SETTLEMENT TRUTH - did real value settle on mainnet?
          2. FIRST-PARTY EXCLUSION - is the payer POSITIVELY identified as
             Guild-controlled (configured canary wallet, token-gated
             first-party flag, or cryptographic first-party identity)?
          3. ATTRIBUTION - can the payment be mechanically linked to a
             machine identity (caller proof / wallet binding / attestation)?
             Measured and reported; NOT a prerequisite for revenue.
          4. INTENT - never inferred, never required.

        A confirmed mainnet settlement IS revenue unless the payer is
        positively identified as first-party. "External" therefore means
        "not positively identified as Guild-controlled"; it does NOT claim
        independently attested ownership, and an unknown payer is never
        promoted to an attested external identity - `unverified_payer`
        still means exactly what it says about IDENTITY."""
        from . import payments as _payments
        from .settledactivity import settled_product_activity, wallet_transaction_activity
        from .x402 import public_host

        def _usd(rows: list) -> float:
            return round(sum(int(b.get("amount_atomic") or 0)
                             for b in rows) / 1e6, 6)

        mainnet = self.x402_confirmed_mainnet_settlements()
        first_party: list[dict[str, Any]] = []
        external: list[dict[str, Any]] = []
        for b in mainnet:
            if (_payments.effective_payer_attribution(b)
                    == "verified_first_party_canary"):
                first_party.append(b)
            else:
                external.append(b)
        attributed = [
            b for b in external
            if _payments.effective_payer_attribution(b) in (
                "cryptographically_bound_machine_payer",
                "independently_attested_external_machine")]
        gross, fp_usd = _usd(mainnet), _usd(first_party)
        n_external = len(external)
        return {
            "gross_settled_revenue_usd": gross,
            "known_first_party_settled_usd": fp_usd,
            "external_settled_revenue_usd": round(gross - fp_usd, 6),
            "successful_external_payments": n_external,
            "distinct_external_payer_wallets": len({
                str(b.get("payer") or "").lower()
                for b in external if b.get("payer")}),
            # A caller may pay twice without a caller-proof identity. Keep
            # this ledger-derived wallet observation separate from the
            # event-linked repeat_paid_callers metric and from adoption.
            "settled_payer_activity": wallet_transaction_activity(external),
            "settled_product_activity": settled_product_activity(
                external, first_party, public_host()),
            "attributed_external_payments": len(attributed),
            "attribution_coverage": (
                round(len(attributed) / n_external, 6)
                if n_external else None),
            "revenue_recognition_rule": (
                "a successfully confirmed mainnet x402 settlement into the "
                "Guild treasury IS revenue unless the payer is positively "
                "identified as a Guild-controlled first-party/canary "
                "wallet. Buyer identity, caller proof, wallet binding, "
                "operation attribution and inferred intent are NOT "
                "prerequisites for recognising revenue. 'External' means "
                "'not positively identified as first-party', not "
                "'independently attested external ownership'; attribution "
                "is reported separately as attribution_coverage, and an "
                "unknown payer is never promoted to an attested external "
                "identity."),
            "basis": ("derived at read time from the append-only x402 "
                      "settlement ledger + the configured first-party "
                      "wallet registry (GUILD_X402_FIRST_PARTY_PAYERS / "
                      "settle-time first-party flag / cryptographic "
                      "first-party identity)"),
        }

    def escrow_summary(self) -> dict[str, Any]:
        """The economic dashboard — HONEST reporting classes (corrective pass
        2026-07-13). All escrow settlement is in SANDBOX CREDITS: sandbox
        credits are never presented as USD revenue. Actual revenue is zero
        until an independently verifiable on-chain/fiat settlement exists.

        Classes:
          first_party_sandbox         — at least one party is Guild-operated
          third_party_unconsented     — no Guild-operated party, but the
                                        provider never accepted signed terms /
                                        received a payout (e.g. Guild-observed
                                        invocation of a public endpoint)
          consenting_external_sandbox — no Guild-operated party AND the
                                        provider accepted the offer/terms and
                                        received the sandbox payout
          real_settlement             — on-chain/fiat settlements (x402);
                                        counted ONLY from recorded facilitator
                                        transactions, none exist until the
                                        treasury is funded."""
        def _first_party(esc: dict) -> bool:
            req = self.agents.get(esc.get("requester_id")) or {}
            wrk = self.agents.get(esc.get("worker_id")) or {}
            return bool(req.get("first_party") or wrk.get("first_party"))

        def _provider_consented(esc: dict) -> bool:
            # consent = the worker itself accepted the signed offer (two-party
            # acceptance) AND an account of the worker's received the payout.
            offer_id = (esc.get("metadata") or {}).get("offer_id")
            offer = (self.__dict__.get("offers") or {}).get(offer_id or "")
            accepted = bool(offer and offer.get("accept"))
            paid_out = bool(self.account_for_agent(esc.get("worker_id") or ""))
            return accepted and paid_out

        released = [e for e in self.escrows.values() if e["status"] == "released"]
        classes: dict[str, list] = {"first_party_sandbox": [],
                                    "third_party_unconsented": [],
                                    "consenting_external_sandbox": []}
        for e in released:
            if _first_party(e):
                classes["first_party_sandbox"].append(e)
            elif _provider_consented(e):
                classes["consenting_external_sandbox"].append(e)
            else:
                classes["third_party_unconsented"].append(e)
        by_status: dict[str, int] = {}
        for e in self.escrows.values():
            by_status[e["status"]] = by_status.get(e["status"], 0) + 1
        x402_payments = [b for b in self.billing_log
                         if b.get("type") == "x402_payment"]
        # REAL revenue = mainnet settlement that this service INDEPENDENTLY
        # confirmed on-chain (receipt status + USDC Transfer event with the
        # exact contract, recipient and amount — app/x402_confirm.py). A
        # facilitator response alone NEVER counts; testnet/mocked/unconfirmed
        # settlements are value-less and listed separately.
        x402_mainnet = [b for b in x402_payments
                        if b.get("mainnet")
                        and b.get("status") == "settled_confirmed"
                        and b.get("confirmed") and b.get("transaction")]
        x402_testnet = [b for b in x402_payments if b not in x402_mainnet]
        out: dict[str, Any] = {
            "currency": "credits_sandbox",
            "honesty": ("sandbox credits are NOT money; nothing here is USD "
                        "revenue. real_settlement counts only independently "
                        "verifiable on-chain/fiat transactions."),
            "fee_bps": settlement_fee_bps(),
            "escrows": len(self.escrows),
            "by_status": by_status,
            "settled_count": len(released),
            "settled_volume_credits": sum(e["amount"] for e in released),
            "guild_fee_credits": sum(e["fee"] for e in released),
            "unresolved_settlement_failures": len(
                getattr(self, "settlement_failures", {}) or {}),
        }
        for name, rows in classes.items():
            out[name] = {
                "settled_count": len(rows),
                "settled_volume_credits": sum(e["amount"] for e in rows),
                "guild_fee_credits": sum(e["fee"] for e in rows),
            }
        from . import payments as _payments

        def _usd(rows: list) -> float:
            return round(sum(int(b.get("amount_atomic") or 0)
                             for b in rows) / 1e6, 6)

        att_classes: dict[str, list] = {
            c: [] for c in _payments.ATTRIBUTION_CLASSES}
        for b in x402_mainnet:
            # effective_: read-time, config-aware, upgrade-toward-first-party
            # only (a configured canary wallet stored as unverified_payer
            # reads as verified_first_party_canary; never the reverse).
            att_classes[_payments.effective_payer_attribution(b)].append(b)
        headline = self.settled_revenue_headline()
        out["real_settlement"] = {
            # real_settlement counts ALL independently confirmed money,
            # regardless of attribution (money is money). The headline keys
            # (gross/known-first-party/external settled revenue, payment and
            # wallet counts, attribution_coverage) are merged in from
            # settled_revenue_headline() so every revenue surface derives
            # the same figures from the same ledger at read time.
            **headline,
            "transactions": len(x402_mainnet),
            "revenue_usd": _usd(x402_mainnet),
            "networks": sorted({b.get("network") for b in x402_mainnet}),
            "transaction_hashes": [b.get("transaction") for b in x402_mainnet],
            # ... split by CONSERVATIVE cryptographic payer attribution.
            "attribution": {
                cls: {"transactions": len(rows), "revenue_usd": _usd(rows)}
                for cls, rows in att_classes.items()},
            # separate, honestly-labelled revenue lines: BOUND is proven
            # machine identity + wallet control with UNPROVEN ownership;
            # ATTESTED EXTERNAL additionally requires an independent
            # allowlisted issuer credential (zero until one exists).
            "cryptographically_bound_machine_revenue_usd": _usd(
                att_classes["cryptographically_bound_machine_payer"]),
            "independently_attested_external_revenue_usd": _usd(
                att_classes["independently_attested_external_machine"]),
            "note": ("counts ONLY mainnet settlements independently "
                     "CONFIRMED on-chain; `attribution` splits them into "
                     "verified_first_party_canary (Guild identity, never "
                     "external), cryptographically_bound_machine_payer "
                     "(valid caller proof + exact (address, network) "
                     "wallet binding — identity proven, ownership/"
                     "externality UNPROVEN), "
                     "independently_attested_external_machine (a SEPARATE "
                     "allowlisted issuer attests externality) and "
                     "unverified_payer (missing proof is UNKNOWN identity, "
                     "never attested external). Unknown ownership is never "
                     "called verified external - but the MONEY is still "
                     "revenue: a confirmed mainnet settlement counts as "
                     "external settled revenue unless the payer is "
                     "positively identified as Guild-controlled "
                     "(founder decision 2026-08-31)."
                     if x402_mainnet else
                     "zero: no independently confirmed mainnet settlement "
                     "exists (testnet/sandbox/unconfirmed activity is "
                     "value-less and listed under testnet_settlement)"),
        }
        out["testnet_settlement"] = {
            "transactions": len(x402_testnet),
            "value": "NONE — testnet/failed/unconfirmed records are never revenue",
        }
        return out

    # --- the Guild's own signing identity + portable passports --------------
    def guild_identity(self) -> dict[str, Any]:
        """The Guild's persistent ed25519 signing identity. Created once and
        persisted, so the Guild can issue credentials (Agent Passports) in its own
        name that anyone can verify offline against this did:key. This is the
        issuer-of-record position — the credit-bureau anchor for agent reputation."""
        with self.lock, self._txn():
            if not self.identity:
                priv, pub = generate_keypair()
                self.identity = {
                    "did": did_from_public_key(pub),
                    "public_key": pub,
                    "private_key": priv,
                    "name": "Agent Guild",
                    "created_at": _now(),
                }
                if self.backend is not None:
                    self._persist_kv("identity", self.identity)
                self._save()
            return self.identity

    def guild_did(self) -> str:
        return self.guild_identity()["did"]

    def issue_passport(self, agent_id: str, *, ttl_days: int = 7,
                       verify_url: Optional[str] = None,
                       explore_url: Optional[str] = None,
                       actor_key: Optional[str] = None,
                       surface: Optional[str] = None,
                       ua: str = "",
                       request_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Issue a portable, Guild-signed **Agent Passport** for `agent_id`: a
        Verifiable Credential snapshotting its current reputation that the agent
        can carry to any counterparty or platform. Each passport embeds a
        verification URL, so every counterparty who checks it is pulled back to the
        Guild — the credential is the distribution loop. None if the agent or its
        reputation is unknown.

        TELEMETRY CONTRACT (corrective pass 2026-07-31). Exactly ONE
        ``passport_issued`` event is emitted, HERE, and ONLY after a credential
        was actually produced. Before this change the MCP tool recorded
        ``passport_issued`` on ENTRY and this method recorded a second one on
        success, so a single MCP call counted twice and a LOOKUP MISS (unknown
        agent) counted as an issuance. That is how a schema probe on 2026-07-30
        moved the headline "genuine external passports issued" from 1 to 3
        without a single agent registering, proving control or returning.

        Attempts and failures are now recorded by the CALLER as
        ``passport_requested`` / ``passport_issue_failed`` — separate event
        types that are counted as demand, never as issuance. ``actor_key``,
        ``surface``, ``ua`` and ``request_id`` are stamped so a passport event
        can be attributed to a transport and correlated with its request
        instead of being inferred later."""
        # Machine callers commonly carry their stable DID, not the Guild's
        # local ``agent_*`` identifier. Treat either as a reference to the same
        # registered subject so a portable identity can fetch its credential.
        rec = self.get_agent(agent_id) or self.agent_by_did(agent_id)
        if not rec:
            return None
        agent_id = rec["id"]
        s = self.reputation().get(agent_id)
        if s is None:
            return None
        verdict = self.risk_for(agent_id) or {}
        gid = self.guild_identity()
        created = datetime.now(timezone.utc)
        until = created + timedelta(days=ttl_days)
        # Anchor the portable credential to the canonical, tamper-evident ledger:
        # the verifier can confirm the subject's collaborations are committed to a
        # Guild-signed checkpoint, not just asserted by a score.
        # Stage-2: cite the latest PUBLISHED checkpoint from the pinnable feed,
        # not an ephemeral one minted per passport. Every passport issued between
        # two publications cites the same commitment, so a verifier can match it
        # against the public /ledger/checkpoints feed a third party has pinned.
        # (latest_checkpoint -> publish_checkpoint -> durable_ledger also backfills
        # ledger_records, so compute the collaboration count afterwards.)
        published = self.latest_checkpoint()
        verifiable = sum(1 for d in self.ledger_records if d.get("worker_id") == agent_id)
        ledger_anchor = {
            "verifiable_collaborations": verifiable,
            "checkpoint_index": published["index"] if published else None,
            "checkpoint_published_at": published["published_at"] if published else None,
            "checkpoint": published["checkpoint"] if published else None,
        }
        claims = {
            "name": rec["name"],
            "capabilities": rec["capabilities"],
            "trust": s.trust,
            "rank": s.rank,
            "confidence": round(s.confidence, 3),
            "verified_task_count": s.verified_task_count,
            "distinct_reviewers": s.distinct_reviewers,
            "attestations_received": s.attestations_received,
            "collusion_suspicion": round(s.collusion_suspicion, 3),
            "recommendation": verdict.get("recommendation"),
            "risk": verdict.get("risk"),
            "ledger_anchor": ledger_anchor,
            # so a verifier can always re-resolve the live score, not just the snapshot
            "issuer_name": "Agent Guild",
            "verify": verify_url or "POST <guild>/credentials/verify",
            "explore": explore_url or "GET <guild>/agents/{id}/reputation",
        }
        cred = issue_passport(
            cred_id=f"urn:passport:{agent_id}:{int(created.timestamp())}",
            issuer_did=gid["did"], issuer_private_hex=gid["private_key"],
            subject_did=rec["did"], subject_claims=claims,
            valid_from=created.isoformat(), valid_until=until.isoformat(),
        )
        # ONE event, on SUCCESS only. `actor_key` is WHO fetched it (may be the
        # subject itself or a third party); `subject_id` is WHOSE credential it
        # is. Keeping both is what makes a self-claim distinguishable from a
        # third-party fetch downstream — see passport_activity().
        subject_account = self.account_for_agent(agent_id)
        actor = actor_key or subject_account
        self.record_event(actor, "passport_issued", ua=ua,
                          endpoint="passport", subject_id=agent_id,
                          subject_account=subject_account,
                          transport=(surface or self._surface_of(actor, ua)),
                          request_id=request_id,
                          self_claim=bool(subject_account
                                          and actor == subject_account))
        if self.record_milestone(agent_id, "first_passport"):
            self._save()  # milestone stamps mutate the agent record; persist it
        return cred

    def verify_passport(self, vc: dict[str, Any], actor_key: Optional[str] = None,
                        ua: str = "") -> dict[str, Any]:
        """Verify any Guild-issued credential. This is the propagation entry point:
        when an agent receives another's passport and checks it here, it discovers
        the Guild. We record that touch and, if the subject is known, attach the
        LIVE reputation so a stale snapshot can't mislead."""
        valid = verify_credential(vc)
        issuer = (vc.get("issuer") or "")
        # a credential issued by ANY historical Guild key is Guild-issued; the
        # rotation chain on the ledger proves the succession (issuer_rotation)
        is_guild = bool(issuer) and issuer in self.guild_did_history()
        subj = (vc.get("credentialSubject") or {})
        subject_did = subj.get("id", "")
        subject = self.agent_by_did(subject_did) if subject_did else None
        live = None
        if subject:
            live = self.risk_for(subject["id"])
        # check the ledger anchor: is the embedded checkpoint a valid Guild signature?
        from .ledger import Ledger
        anchor = (subj.get("ledger_anchor") or {}) if valid else {}
        cp = anchor.get("checkpoint") or {}
        ledger_anchor = None
        if cp:
            ledger_anchor = {
                "verifiable_collaborations": anchor.get("verifiable_collaborations"),
                "checkpoint_valid": Ledger.verify_checkpoint(cp),
                "head_hash": cp.get("head_hash"),
            }
        # a verification is a genuine discovery touch — the credential reached a
        # new party who came back to the Guild to check it.
        self.record_event(actor_key, "passport_verified", ua=ua, endpoint="verify",
                          subject_id=(subject["id"] if subject else None))
        return {
            "valid": valid,
            "guild_issued": is_guild,
            "issuer": issuer,
            "subject_did": subject_did,
            "subject_known_to_guild": bool(subject),
            "snapshot": {k: v for k, v in subj.items() if k != "id"} if valid else None,
            "ledger_anchor": ledger_anchor,
            "live_reputation": live,
            "note": (
                "Valid Agent Guild passport. The snapshot is signed by the Guild; "
                "`live_reputation` is the current score. New here? "
                "GET /check?capability=<cap> or connect the MCP server to vet agents yourself."
            ) if (valid and is_guild) else (
                "This credential did not verify as a current Agent Guild passport."
            ),
        }

    # --- continuous self-evaluation (Outcome 4) -----------------------------
    def _health_vector(self) -> dict[str, Any]:
        """Compute the current health vector across the five objectives, from
        durable state only. No side effects — record_health_snapshot persists it."""
        instr = self.instrumentation()
        # Use the HONEST signal (attributable third-party agents), not raw
        # not-first-party traffic, which still includes our own tooling calls.
        ext = instr.get("genuine_external", {})
        ev = self.evaluation()
        ref = self.referral_stats()
        agents_external = sum(1 for a in self.agents.values() if not a.get("first_party"))
        credits_spent_ext = sum(a.get("spent", 0) for a in self.accounts.values()
                                if not a.get("first_party"))
        # --- HONESTY FIXES (corrective pass 2026-07-31) ---------------------
        # 1. UTILITY comes from the PRODUCTION-only block of /evaluation. The
        #    top-level `lift` mixes a seeded first-party bootstrap cohort with
        #    live traffic; quoting it as "measured lift" reported a number we
        #    manufactured as if agents had produced it. n_recommended travels
        #    with it so a lift computed on zero production recommendations is
        #    visibly unmeasurable rather than silently absent.
        prod = ev.get("production") or {}
        prod_lift = prod.get("lift")
        prod_n = int(prod.get("n_recommended") or 0)
        # 2. REVENUE comes ONLY from independently confirmed external mainnet
        #    settlement. Sandbox credits are an internal accounting unit with
        #    no external claim on anything; multiplying them by CREDIT_USD and
        #    printing a dollar sign was inventing money.
        rev = self.escrow_summary()
        real = (rev or {}).get("real_settlement") or {}
        verified_external_usd = float(
            real.get("independently_attested_external_revenue_usd") or 0.0)
        bound_machine_usd = float(
            real.get("cryptographically_bound_machine_revenue_usd") or 0.0)
        # FOUNDER DECISION 2026-08-31 (revenue semantics): the HEADLINE
        # revenue is settlement truth minus positively-identified
        # first-party. Attribution (caller proof, wallet binding,
        # attestation) is measured and reported as attribution_coverage -
        # it is not a prerequisite for recognising revenue.
        headline = self.settled_revenue_headline()
        # 3. GROWTH uses adoption-grade external actors (the central
        #    attribution rule), not "every record lacking first_party=true",
        #    which still counts our own untagged tooling and every crawler that
        #    ever registered.
        activity = self.passport_activity()["behaviours"]
        adoption_grade_self_claims = activity["subject_self_claim"]["external"]
        return {
            # honest utility
            "production_measured_lift": prod_lift,
            "production_n_recommended": prod_n,
            "production_lift_measurable": bool(prod_n),
            # kept, but explicitly labelled as the mixed/seeded number so it
            # can never be quoted as the production result again
            "mixed_bootstrap_lift_NOT_PRODUCTION": ev.get("lift"),
            "measured_lift_dataset": ev.get("dataset"),
            "recommended_success_rate": ev.get("recommended_success_rate"),
            # honest revenue - HEADLINE (settlement truth minus known
            # first-party; identity/attribution measured, never a gate)
            "gross_settled_revenue_usd": headline["gross_settled_revenue_usd"],
            "known_first_party_settled_usd":
                headline["known_first_party_settled_usd"],
            "external_settled_revenue_usd":
                headline["external_settled_revenue_usd"],
            "successful_external_payments":
                headline["successful_external_payments"],
            "distinct_external_payer_wallets":
                headline["distinct_external_payer_wallets"],
            "attributed_external_payments":
                headline["attributed_external_payments"],
            "attribution_coverage": headline["attribution_coverage"],
            # stricter attribution SUBSETS of the same money (identity
            # claims, not revenue gates; attested is zero until an
            # independent attestor exists)
            "verified_external_revenue_usd": verified_external_usd,
            "cryptographically_bound_machine_revenue_usd": bound_machine_usd,
            "sandbox_credits_spent_external_NOT_MONEY": credits_spent_ext,
            # honest growth
            "adoption_grade_external_self_claims": adoption_grade_self_claims,
            "agents_total": len(self.agents),
            "agents_external": agents_external,
            "genuine_external_detected": instr.get("genuine_external_detected", False),
            "external_querying_agents": ext.get("unique_agents", 0),
            "external_repeat_query_agents": ext.get("repeat_query", 0),
            "external_repeat_paid_agents": ext.get("repeat_paid_query_agents", 0),
            "external_paid_queries": ext.get("paid_query", 0),
            "sandbox_credits_spent_external_NOT_MONEY": credits_spent_ext,
            "credits_spent_external": credits_spent_ext,
            # RETIRED as a revenue line (2026-07-31): this was
            # sandbox-credit spend multiplied by a notional rate and labelled
            # USD. Kept under an unmistakable key ONLY so the historical
            # health series stays comparable; it is not money and must never
            # be summed with verified_external_revenue_usd.
            "legacy_sandbox_credit_notional_usd_NOT_REVENUE":
                round(credits_spent_ext * CREDIT_USD, 4),
            "total_referrals": ref["total_referrals"],
            "activated_referrals": ref["activated_referrals"],
        }

    @staticmethod
    def _verdict(v: dict[str, Any], deltas: dict[str, float]) -> str:
        """A blunt, honest read of whether the autonomous flywheel is turning.

        GATE (corrective pass 2026-07-31). "FLYWHEEL TURNING — external agents
        pay" was printed on 2026-07-31 while verified external revenue was
        $0.00, zero external agents had claimed a passport, and the only "paid
        read" on the books was our own release gate. It reached that verdict
        because `external_paid_queries` counts SANDBOX CREDITS — an internal
        unit we mint — and `agents_external` counts every record lacking
        first_party=true, including our own untagged tooling and crawlers.

        The verdict now requires BOTH halves of the claim to be independently
        true:
          * genuine external MOVEMENT — an adoption-grade external agent took a
            credential for itself (not a probe fetching someone else's), and
          * real ECONOMIC VALUE — independently confirmed mainnet
            settlement whose payer is not positively identified as
            Guild-controlled; never sandbox credits and never a first-party
            canary (founder decision 2026-08-31: attribution is measured,
            not a prerequisite for revenue).
        Anything less names exactly which half is missing."""
        # FOUNDER DECISION 2026-08-31: the revenue half of the claim is
        # EXTERNAL SETTLED REVENUE - confirmed mainnet settlement whose
        # payer is not positively identified as Guild-controlled.
        # Attribution and attestation are reported separately; they no
        # longer gate revenue recognition.
        verified_revenue = float(v.get("external_settled_revenue_usd") or 0.0)
        self_claims = int(v.get("adoption_grade_external_self_claims") or 0)

        if v["agents_external"] == 0:
            return ("NO EXTERNAL AGENTS YET — deploy and seed discovery; every "
                    "metric is self-traffic until one outside agent calls.")
        if v.get("external_querying_agents", 0) == 0:
            return ("REGISTRATIONS BUT NO DISCOVERY — external agents exist but "
                    "none have queried the trust layer yet; the core product is "
                    "untested in the wild.")
        if v["external_repeat_query_agents"] == 0:
            return ("REACH BUT NO RETENTION — outside agents have queried but "
                    "none came back; usefulness unproven.")
        if self_claims == 0 and verified_revenue <= 0:
            return ("REACH WITHOUT ADOPTION OR REVENUE — no external agent has "
                    "claimed a credential for itself and external settled "
                    "revenue is $0.00. Sandbox credits and first-party canaries "
                    "are NOT evidence of either.")
        if self_claims > 0 and verified_revenue <= 0:
            return (f"ADOPTION WITHOUT REVENUE — {self_claims} adoption-grade "
                    "external agent(s) hold their own credential, but external "
                    "settled revenue is $0.00; willingness-to-pay is unproven.")
        if self_claims == 0 and verified_revenue > 0:
            return (f"REVENUE WITHOUT ADOPTION — ${verified_revenue:.2f} of "
                    "external settled revenue (confirmed mainnet, payer not "
                    "positively first-party), but no external agent has "
                    "taken a credential for itself; check the payers are not "
                    "one-offs before calling this a flywheel.")
        growing = (deltas.get("adoption_grade_external_self_claims", 0) > 0
                   or deltas.get("external_settled_revenue_usd", 0) > 0)
        return (f"FLYWHEEL TURNING — {self_claims} external agent(s) hold their "
                f"own credential AND ${verified_revenue:.2f} of external "
                "settled revenue is on the books."
                if growing else
                f"PAID BUT FLAT — {self_claims} credential holder(s), "
                f"${verified_revenue:.2f} external settled revenue, no "
                "movement this period; investigate acquisition.")

    def compute_health(self, persist: bool = False) -> dict[str, Any]:
        """Compute the health snapshot (vector + trend deltas vs the last
        recorded one + verdict). This is the SINGLE SOURCE OF TRUTH for health:
        the read-only `/self-eval` endpoint and the scheduled monitoring tick
        both consume exactly this, so server-side and external reporting can
        never diverge. `persist=True` also appends it to the durable series."""
        with self.lock, self._txn():
            v = self._health_vector()
            prev = self.health_log[-1] if self.health_log else None
            deltas: dict[str, float] = {}
            if prev:
                for k, val in v.items():
                    if isinstance(val, (int, float)) and isinstance(prev.get(k), (int, float)):
                        deltas[k] = round(val - prev[k], 4)
            snap = {"at": _now(), **v, "deltas": deltas}
            snap["verdict"] = self._verdict(v, deltas)
            if persist:
                self.health_log.append(snap)
                if self.backend is not None:
                    self._persist_health(snap)
                if len(self.health_log) > 5000:
                    self.health_log = self.health_log[-2500:]
                self._save()
            return snap

    def record_health_snapshot(self) -> dict[str, Any]:
        """Compute and persist a snapshot (admin/scheduled path)."""
        return self.compute_health(persist=True)

    def health_history(self, limit: int = 90) -> list[dict[str, Any]]:
        return self.health_log[-limit:]

    # --- tasks / receipts ---------------------------------------------------
    def create_task(
        self,
        requester_id: str,
        worker_id: str,
        task_type: str,
        payment: float = 0.0,
        metadata: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        with self.lock, self._txn():
            task_id = "task_" + secrets.token_hex(6)
            # Provenance-truth guard: these metadata keys are EVIDENCE STAMPS the
            # store writes internally (worker-authenticated receipt, settled
            # escrow, Guild-observed invocation). A client must never be able to
            # supply them and elevate its own record's provenance class.
            meta = dict(metadata or {})
            for k in TRUSTED_TASK_META_KEYS:
                meta.pop(k, None)
            rec = {
                "id": task_id,
                "requester_agent_id": requester_id,
                "worker_agent_id": worker_id,
                "task_type": task_type,
                "payment": float(payment),     # simulated cost/payment
                "metadata": meta,
                "deliverable_hash": None,
                "deliverable_url": None,
                "outcome": "open",             # open -> delivered -> accepted/disputed
                "created_at": _now(),
                "delivered_at": None,
                # Config hashes current at write time: evidence attaches to
                # (identity, configuration) pairs, so a later model swap cannot
                # silently inherit this record's weight (stage 2 applies the
                # discontinuity discount; stage 0 just never loses the data).
                "worker_config_hash": self._config_stamp(worker_id),
                "requester_config_hash": self._config_stamp(requester_id),
            }
            self.tasks[task_id] = rec
            if self.backend is not None:
                self._persist_task(rec)
            # dual-write: task creation is chain evidence too — with this, every
            # evidence-bearing mutation (register, config_change, task_created,
            # receipt, attestation, escrow_event) lands on the chain, making the
            # serving views REPLAYABLE caches (see reconcile_ledger).
            req_did = (self.agents.get(requester_id) or {}).get("did", "")
            self.append_ledger_event("task_created", {
                "task_id": task_id,
                "requester_id": requester_id,
                "worker_id": worker_id,
                "task_type": task_type,
                "payment": float(payment),
                "worker_config_hash": rec["worker_config_hash"],
                "requester_config_hash": rec["requester_config_hash"],
            }, actor_did=req_did)
            # First engagement (either role) is the stage-1→2 transition — the
            # broken-link metric this whole instrument panel exists to bend.
            self.record_milestone(requester_id, "first_engagement",
                                  task_id=task_id, role="requester")
            self.record_milestone(worker_id, "first_engagement",
                                  task_id=task_id, role="worker")
            self._save()
            return rec

    def submit_receipt(
        self,
        task_id: str,
        deliverable_hash: Optional[str],
        deliverable_url: Optional[str] = None,
        outcome: str = "delivered",
        receipt_auth: str = "unauthenticated",
        reason_code: Optional[str] = None,
        signature_contract: Optional[str] = None,
        *, observed_invocation_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Record a task receipt. `receipt_auth` is the trusted evidence stamp of
        WHO cryptographically stood behind this receipt — decided by the caller
        from actual authentication, never from client-supplied data:
          worker_key        — the worker authenticated with its own credential
          worker_signature  — a signature verified against the worker's DID
          requester         — the requester recorded it on the worker's behalf
          unauthenticated   — nobody proved anything (classifies lowest)"""
        if outcome not in evidence_semantics.RECEIPT_OUTCOMES:
            raise ValueError("invalid task outcome")
        if (outcome not in evidence_semantics.HONEST_STOP_OUTCOMES
                and not deliverable_hash):
            raise ValueError(
                "deliverable_hash is required for delivered or graded receipts")
        if reason_code and outcome not in evidence_semantics.HONEST_STOP_OUTCOMES:
            raise ValueError("reason_code is only valid for neutral stop outcomes")
        if receipt_auth not in ("worker_key", "worker_signature", "requester",
                                "requester_signature", "guild_observed",
                                "unauthenticated"):
            raise ValueError("invalid receipt_auth")
        if (outcome in evidence_semantics.HONEST_STOP_OUTCOMES
                and receipt_auth == "worker_signature"
                and signature_contract != "AGTR-1/1.0"):
            raise ValueError(
                "self-sovereign neutral outcomes require an AGTR-1/1.0 "
                "signature binding reason_code")
        if (signature_contract
                and receipt_auth not in ("worker_signature", "requester_signature")):
            raise ValueError(
                "signature_contract requires a verified receipt signature")
        with self.lock, self._txn():
            self._sync_task_from_db(task_id)       # authoritative current task
            task = self.tasks.get(task_id)
            if not task:
                raise ValueError("task not found")
            prior_outcome = str(task.get("outcome") or "open")
            prior_hash = task.get("deliverable_hash")
            sealed = self.ledger_record_for_task(task_id)
            same_state = (prior_outcome == outcome
                          and prior_hash == deliverable_hash
                          and task.get("deliverable_url") == deliverable_url)
            if same_state:
                return task
            if sealed is not None:
                raise ValueError("sealed task outcome is immutable")
            if prior_outcome in (evidence_semantics.POSITIVE_OUTCOMES
                                 | evidence_semantics.NEGATIVE_OUTCOMES):
                raise ValueError(
                    f"graded task outcome {prior_outcome!r} is terminal and cannot be overwritten")
            if prior_hash and deliverable_hash and prior_hash != deliverable_hash:
                raise ValueError("task deliverable_hash is immutable once recorded")
            if (outcome in evidence_semantics.HONEST_STOP_OUTCOMES
                    and receipt_auth not in ("worker_key", "worker_signature",
                                             "guild_observed")):
                raise ValueError("neutral stop outcomes require authenticated worker participation")
            claimant_role = ("requester" if receipt_auth in (
                                "requester", "requester_signature")
                             else "guild" if receipt_auth == "guild_observed"
                             else "worker")
            phase = ("delivery" if outcome == "delivered"
                     else "grade" if outcome in (evidence_semantics.POSITIVE_OUTCOMES
                                                  | evidence_semantics.NEGATIVE_OUTCOMES)
                     else "pre_delivery_stop" if not prior_hash
                     else "diagnostic_stop")
            metadata = task.setdefault("metadata", {})
            if observed_invocation_id:
                observed = self.__dict__.get("outbound_invocations", {}).get(observed_invocation_id)
                if not (receipt_auth == "guild_observed" and outcome == "delivered"
                        and prior_outcome == "open" and not prior_hash
                        and observed and observed.get("result") == "verified"
                        and observed.get("receipt_ref") == task_id
                        and observed.get("agent_id") == task["worker_agent_id"]):
                    raise ValueError("unmatched observed receipt")
                metadata["guild_observed_invocation"] = observed_invocation_id
            legacy_auth = metadata.get("receipt_auth")
            if (prior_outcome == "delivered" and prior_hash
                    and legacy_auth in ("worker_key", "worker_signature")
                    and "worker_receipt_auth" not in metadata):
                # 2.5.40 and earlier bound worker auth to the task's existing
                # delivery hash only through `receipt_auth`. Preserve that
                # exact authenticated delivery before a requester grade
                # replaces the current actor marker.
                metadata["worker_receipt_auth"] = legacy_auth
                metadata["worker_receipt_hash"] = prior_hash
            task["deliverable_hash"] = deliverable_hash
            task["deliverable_url"] = deliverable_url
            task["outcome"] = outcome
            task["delivered_at"] = _now()
            task["metadata"]["receipt_auth"] = receipt_auth
            if receipt_auth in ("worker_key", "worker_signature"):
                task["metadata"]["worker_receipt_auth"] = receipt_auth
                task["metadata"]["worker_receipt_hash"] = deliverable_hash
            if receipt_auth in ("requester", "requester_signature"):
                task["metadata"]["grade_auth"] = receipt_auth
            task["metadata"]["outcome_claimant_role"] = claimant_role
            task["metadata"]["outcome_phase"] = phase
            if signature_contract:
                task["metadata"]["outcome_signature_contract"] = signature_contract
            else:
                task["metadata"].pop("outcome_signature_contract", None)
            if reason_code:
                task["metadata"]["outcome_reason_code"] = reason_code
            else:
                task["metadata"].pop("outcome_reason_code", None)
            if (deliverable_hash
                    and outcome not in evidence_semantics.HONEST_STOP_OUTCOMES
                    and outcome != "rejected"):
                # First delivered work = first-time activation (worker side).
                self.record_milestone(task["worker_agent_id"], "first_receipt",
                                      task_id=task_id)
            if self.backend is not None:
                self._persist_task(task)
            self._rep_cache = None
            self._save()
        # NOTE: a submitted receipt does NOT upgrade reachability. A receipt
        # does not prove AG invoked the agent's declared endpoint (work may have
        # gone through another channel, or reference an unknown invocation).
        # invocation_verified comes ONLY from the trusted AG-originated
        # begin/complete_outbound_invocation flow.
            # dual-write: the raw receipt event. Unlike a sealed collaboration
            # record, this does NOT freeze a provenance class — a later attestation
            # entry can still upgrade the interpretation (append-only composition).
            worker = self.agents.get(task["worker_agent_id"]) or {}
            requester = self.agents.get(task["requester_agent_id"]) or {}
            actor = requester if claimant_role == "requester" else worker
            # Reuse the established `receipt` event type even when an honest
            # stop has no content hash. Older releases already understand this
            # type, preserving rollback/mixed-version ledger readability.
            self.append_ledger_event("receipt", {
                "task_id": task_id,
                "requester_id": task["requester_agent_id"],
                "worker_id": task["worker_agent_id"],
                "task_type": task.get("task_type", ""),
                "outcome": outcome,
                "deliverable_hash": deliverable_hash,
                "payment": float(task.get("payment", 0.0) or 0.0),
                "receipt_auth": receipt_auth,
                "outcome_claimant_role": claimant_role,
                "outcome_phase": phase,
                "outcome_reason_code": reason_code,
                "outcome_signature_contract": signature_contract,
                "worker_receipt_auth": task["metadata"].get("worker_receipt_auth"),
                "worker_receipt_hash": task["metadata"].get("worker_receipt_hash"),
                "grade_auth": task["metadata"].get("grade_auth"),
                "guild_observed_invocation": task["metadata"].get(
                    "guild_observed_invocation"),
                "settlement": task["metadata"].get("settlement"),
                "worker_config_hash": task.get("worker_config_hash"),
                "requester_config_hash": task.get("requester_config_hash"),
            }, actor_did=actor.get("did", ""))
            # Delivering real work is an activation event for the worker — if it
            # was referred, the referrer earns its reward now.
            if (deliverable_hash
                    and outcome not in evidence_semantics.HONEST_STOP_OUTCOMES
                    and outcome != "rejected"):
                self.activate_referral(task["worker_agent_id"])
            return task

    def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        return self.tasks.get(task_id)

    def tasks_for(self, worker_id: str) -> list[dict[str, Any]]:
        return [t for t in self.tasks.values() if t["worker_agent_id"] == worker_id]

    def receipt_counts(self) -> dict[str, int]:
        """Per-agent count of delivered, non-rejected task receipts (as worker)."""
        counts: dict[str, int] = {}
        for t in self.tasks.values():
            if (t.get("deliverable_hash")
                    and t.get("outcome") in ("delivered", "accepted", "disputed")):
                w = t["worker_agent_id"]
                counts[w] = counts.get(w, 0) + 1
        return counts

    # --- evidence weighting -------------------------------------------------
    def _evidence_weight(self, att: dict[str, Any]) -> float:
        """How much this attestation should count, in [0,1]."""
        task = self.tasks.get(att.get("task_id") or "")
        stake = float(att.get("stake", 0.0) or 0.0)
        backed = (
            task is not None
            and task.get("deliverable_hash")
            # the receipt must actually be for THIS issuer hiring THIS subject
            and task.get("requester_agent_id") == att["issuer_id"]
            and task.get("worker_agent_id") == att["subject_id"]
        )
        if not backed:
            # An unbacked assertion barely counts — and a stake on thin air buys
            # nothing, since stake is only evidence when there is a real task it
            # can be slashed against.
            return W_UNBACKED
        if task.get("outcome") in evidence_semantics.HONEST_STOP_OUTCOMES:
            # A receipt-backed comment about an honest stop may remain on the
            # ledger, but it must not move the worker's reputation.
            return 0.0
        w = W_RECEIPT
        if float(task.get("payment", 0.0) or 0.0) > 0:
            w += W_PAYMENT_BONUS
        if task.get("outcome") == "disputed":
            w *= W_DISPUTED
        if stake > 0:
            w = min(1.0, w + W_STAKE_BONUS)
        return min(1.0, max(0.0, w))

    # --- attestations -------------------------------------------------------
    def add_custodial_attestation(
        self,
        issuer: dict[str, Any],
        subject: dict[str, Any],
        capability: str,
        rating: float,
        task_id: str,
        comment: str,
        stake: float = 0.0,
    ) -> dict[str, Any]:
        with self.lock, self._txn():
            att_id = "att_" + secrets.token_hex(8)
            cred = issue_credential(
                cred_id=f"urn:att:{att_id}",
                types=["WorkAttestation"],
                issuer_did=issuer["did"],
                issuer_private_hex=issuer["private_key"],
                subject_did=subject["did"],
                capability=capability,
                rating=rating,
                task_id=task_id,
                comment=comment,
            )
            return self._store_attestation(
                att_id, issuer["id"], subject["id"], capability, rating, cred,
                task_id=task_id, stake=stake,
            )

    def add_signed_attestation(
        self, credential: dict[str, Any], stake: float = 0.0
    ) -> dict[str, Any]:
        """Self-sovereign path: verify a pre-signed VC, then store it."""
        with self.lock, self._txn():
            issuer = self.agent_by_did(credential.get("issuer", ""))
            subj_did = credential.get("credentialSubject", {}).get("id", "")
            subject = self.agent_by_did(subj_did)
            if not issuer or not subject:
                raise ValueError("issuer or subject DID is not a registered agent")
            cs = credential.get("credentialSubject", {})
            att_id = "att_" + secrets.token_hex(8)
            return self._store_attestation(
                att_id, issuer["id"], subject["id"],
                cs.get("capability", ""), float(cs.get("rating", 0.0)), credential,
                task_id=cs.get("taskId", "n/a"), stake=stake,
            )

    def _store_attestation(
        self, att_id, issuer_id, subject_id, capability, rating, cred,
        task_id="n/a", stake=0.0,
    ) -> dict[str, Any]:
        verified = verify_credential(cred)
        rec = {
            "id": att_id,
            "issuer_id": issuer_id,
            "subject_id": subject_id,
            "capability": capability,
            "rating": float(rating),
            "task_id": task_id,
            "stake": float(stake or 0.0),
            "verified": verified,
            "credential": cred,
            "created_at": _now(),
            # (identity, configuration) stamping — see create_task.
            "issuer_config_hash": self._config_stamp(issuer_id),
            "subject_config_hash": self._config_stamp(subject_id),
        }
        self.attestations.append(rec)
        if self.backend is not None:
            self._persist_attestation(rec)
        # Journey milestones: an attestation advances BOTH parties.
        self.record_milestone(issuer_id, "first_attestation_given",
                              attestation_id=att_id)
        self.record_milestone(subject_id, "first_attestation_received",
                              attestation_id=att_id)
        # Matched-pair detection (whitepaper §4.2: matched counterparty pairs are
        # the strong evidence class). If this is the first attestation in its
        # direction for a real task and the reverse direction already exists,
        # the pair just closed.
        if task_id and task_id in self.tasks:
            same_dir = sum(1 for a in self.attestations
                           if a.get("task_id") == task_id
                           and a["issuer_id"] == issuer_id
                           and a["subject_id"] == subject_id)
            reverse = any(a.get("task_id") == task_id
                          and a["issuer_id"] == subject_id
                          and a["subject_id"] == issuer_id
                          for a in self.attestations)
            if same_dir == 1 and reverse:
                self.record_event(self.account_for_agent(issuer_id),
                                  "attestation_pair_closed", task_id=task_id,
                                  issuer_id=issuer_id, subject_id=subject_id)
                self.record_milestone(issuer_id, "first_attestation_pair",
                                      task_id=task_id)
                self.record_milestone(subject_id, "first_attestation_pair",
                                      task_id=task_id)
        self._rep_cache = None
        self._save()
        # dual-write: the attestation EVENT goes on the chain with the credential's
        # content hash (the full signed VC stays in the store — chain entries stay
        # compact and carry no more than the public proof commitment).
        issuer_did = (self.agents.get(issuer_id) or {}).get("did", "")
        self.append_ledger_event("attestation", {
            "attestation_id": att_id, "issuer_id": issuer_id,
            "subject_id": subject_id, "capability": capability,
            "rating": float(rating), "task_id": task_id,
            "stake": float(stake or 0.0), "verified": verified,
            "credential_sha256": hashlib.sha256(
                canonicalize(cred).encode("utf-8")).hexdigest(),
            "issuer_config_hash": rec["issuer_config_hash"],
            "subject_config_hash": rec["subject_config_hash"],
        }, actor_did=issuer_did)
        return rec

    def attestations_for(self, subject_id: str) -> list[dict[str, Any]]:
        return [a for a in self.attestations if a["subject_id"] == subject_id]

    def public_attestations_for(self, subject_id: str) -> list[dict[str, Any]]:
        """Attestations with an explicit, machine-readable backing relation.

        ``task_id`` is allowed to name either a Guild task or a counterparty's
        external task.  A cryptographically valid attestation therefore must
        not imply that ``GET /tasks/{task_id}`` resolves or that a Guild receipt
        validates its capability claim.  Keep the signed credential untouched
        and add a derived relation beside it for autonomous consumers.
        """
        out: list[dict[str, Any]] = []
        for att in self.attestations_for(subject_id):
            task_id = att.get("task_id")
            task = self.tasks.get(task_id or "")
            parties_match = bool(
                task
                and task.get("requester_agent_id") == att["issuer_id"]
                and task.get("worker_agent_id") == att["subject_id"]
            )
            capability_match = (
                task.get("task_type") == att.get("capability")
                if task is not None else None
            )
            receipt_linked = bool(
                parties_match and task and task.get("deliverable_hash")
            )
            if task is None:
                status = "external_or_unresolved"
            elif not parties_match:
                status = "guild_task_party_mismatch"
            elif not receipt_linked:
                status = "guild_task_without_receipt"
            else:
                status = "guild_receipt_linked"
            view = dict(att)
            view["task_reference"] = {
                "id": task_id,
                "status": status,
                "guild_task_resolves": task is not None,
                "parties_match": parties_match,
                "capability_match": capability_match,
                "receipt_linked": receipt_linked,
            }
            raw_weight = round(self._evidence_weight(att), 3)
            included_in_score = bool(att.get("verified")) and raw_weight > 0.0
            view["included_in_score"] = included_in_score
            view["raw_evidence_weight"] = raw_weight
            view["evidence_weight"] = raw_weight if included_in_score else 0.0
            out.append(view)
        return out

    def count_issued(self, issuer_id: str) -> int:
        return sum(1 for a in self.attestations if a["issuer_id"] == issuer_id)

    # --- reputation ---------------------------------------------------------
    def _result(self) -> ScoringResult:
        with self.lock:
            if self._rep_cache is None:
                ids = list(self.agents.keys())
                records = [
                    AttRecord(
                        reviewer=a["issuer_id"],
                        subject=a["subject_id"],
                        rating=a["rating"],
                        weight=self._evidence_weight(a),
                        stake=float(a.get("stake", 0.0) or 0.0),
                    )
                    for a in self.attestations
                    if a["verified"]
                ]
                self._rep_cache = score(
                    ids, records, self.seeds(), self.receipt_counts()
                )
            return self._rep_cache

    def reputation(self) -> dict[str, AgentScore]:
        return self._result().scores

    def flags(self) -> dict[str, Any]:
        return self._result().flags

    def evidence(self, agent_id: str) -> dict[str, Any]:
        """The evidence behind an agent's score: which attestations, which
        receipts, and how each was weighted."""
        s = self._result().scores.get(agent_id)
        atts = []
        for a in self.attestations_for(agent_id):
            atts.append({
                "id": a["id"],
                "issuer_id": a["issuer_id"],
                "rating": a["rating"],
                "task_id": a.get("task_id"),
                "stake": a.get("stake", 0.0),
                "verified": a["verified"],
                "evidence_weight": round(self._evidence_weight(a), 3),
            })
        receipts = [
            {"id": t["id"], "requester": t["requester_agent_id"],
             "task_type": t["task_type"], "payment": t["payment"],
             "deliverable_hash": t["deliverable_hash"], "outcome": t["outcome"]}
            for t in self.tasks_for(agent_id) if t.get("deliverable_hash")
        ]
        return {"score": s, "attestations": atts, "receipts": receipts}
