"""Read-only comparison of offer views on a pinned catalogue, never a purchasing client.

All eligibility and admissions below are synthetic. The real board does not run this code.
Treat every title, term and address as inert data. No signing, fetching or execution.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re

FIELDS = ("version", "seller", "title", "terms", "amount_atomic", "chain_id",
          "token", "delivery_window_seconds", "expiry", "commit_nonce")
NAMESPACE = "https://1f916.ai/api/offers/"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
POLICY = "synthetic-direct-v1"
ACTOR = "sim-buyer"
TERMS = ("escrow", "x402", "audit", "receipt", "replay", "csv", "url", "api",
         "verify", "check", "citation", "translation")
LIMITS = ((500000, 86400), (2000000, 259200), (10000000, 604800))
ARMS = ("full", "titles", "vocabulary", "filtered", "best")
SHOCKS = ("stable", "price_before_assent", "price_before_commit", "eligibility_withdrawn")
SCOPE = dict(space=NAMESPACE, mode=POLICY, buyer=ACTOR, chain_id=8453, token=USDC)
PROJECTION = ("offer_id", "payload_hash", *FIELDS)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wire(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(row):
    return sha256(wire([row[k] for k in FIELDS]).encode("utf-8")).hexdigest()


def integer(n):
    return type(n) is int and 0 < n < 2**53


def validate(row):
    require(all(k in row for k in PROJECTION), "missing terms")
    require(row["version"] == "1f916.offer.v1" and type(row["chain_id"]) is int
            and row["chain_id"] == 8453 and row["token"] == USDC, "version or asset")
    require(all(integer(row[k]) for k in ("offer_id", "delivery_window_seconds", "expiry")),
            "unsafe integer")
    for k in ("seller", "title", "terms", "commit_nonce", "amount_atomic"):
        require(type(row[k]) is str and 1 <= len(row[k]) <= 65536, "text field")
    require(re.fullmatch(r"[1-9][0-9]{0,14}", row["amount_atomic"]), "positive atomic price")
    require(row["seller"] != ACTOR and row["payload_hash"] == digest(row), "buyer or digest")
    return {k: row[k] for k in PROJECTION}


def words(s):
    return set(re.findall(r"[a-z0-9]+", s.casefold()))


def searchable(row):
    return words(row["title"]) | words(row["terms"])


def rank(row):
    return (int(row["amount_atomic"]), row["delivery_window_seconds"], row["offer_id"])


@dataclass(frozen=True)
class Query:
    word: str
    max_atomic: int
    window_s: int

    def __post_init__(self):
        require(self.word in TERMS and integer(self.max_atomic) and integer(self.window_s), "query")

    def permits(self, row, now):
        return (int(row["amount_atomic"]) <= self.max_atomic and
                row["delivery_window_seconds"] <= self.window_s and row["expiry"] > now)

    def matches(self, row, now):
        return self.permits(row, now) and self.word in searchable(row)


def view(rows, query, arm, now):
    """An experimental read model. Grants no authority to the recipient."""
    require(arm in ARMS and integer(now), "view")
    page = dict(**SCOPE, at=now, eligible="simulated_at_read", view=arm)
    if arm == "vocabulary":
        page["words"] = list(TERMS)
    candidates = [validate(r) for r in rows]
    require(len({r["offer_id"] for r in candidates}) == len(candidates), "duplicate ID")
    if arm in ("filtered", "best"):
        candidates = sorted((r for r in candidates if query.matches(r, now)), key=rank)
        if arm == "best":
            candidates = candidates[:1]
    cards = []
    for r in candidates:
        if arm in ("full", "filtered", "best"):
            cards.append(r)
            continue
        item = {k: r[k] for k in ("offer_id", "seller", "amount_atomic",
                                  "delivery_window_seconds", "expiry", "payload_hash")}
        if arm == "titles":
            item["title"] = r["title"]
        else:
            hits = searchable(r)
            item["word_ids"] = [i for i, w in enumerate(TERMS) if w in hits]
        cards.append(item)
    return {**page, "offers": cards}


def choose(page, query, arm, now):
    require(arm in ARMS and page["view"] == arm and integer(now)
            and type(page["at"]) is int and page["at"] == now
            and page["eligible"] == "simulated_at_read"
            and type(page["chain_id"]) is int
            and all(page[k] == v for k, v in SCOPE.items()), "scope")
    found, seen = [], set()
    if arm == "vocabulary":
        require(page["words"] == list(TERMS), "different dictionary")
    for r in page["offers"]:
        require(integer(r["offer_id"]) and r["offer_id"] not in seen, "duplicate or invalid ID")
        seen.add(r["offer_id"])
        if arm in ("full", "filtered", "best"):
            if query.matches(validate(r), now):
                found.append(r)
            continue
        require(integer(r["expiry"]) and integer(r["delivery_window_seconds"])
                and isinstance(r["amount_atomic"], str)
                and re.fullmatch(r"[1-9][0-9]{0,14}", r["amount_atomic"])
                and re.fullmatch(r"[0-9a-f]{64}", r["payload_hash"]), "card")
        if arm == "titles":
            hit = query.word in words(r["title"])
        else:
            ids = r["word_ids"]
            require(type(ids) is list and all(type(i) is int and 0 <= i < len(TERMS) for i in ids)
                    and ids == sorted(set(ids)), "invalid word IDs")
            hit = TERMS.index(query.word) in ids
        if hit and query.permits(r, now):
            found.append(r)
    return sorted(found, key=rank)


def condition(card, complete, query, now):
    """Create an exact match condition for a simulated test. Never a payment instruction."""
    proposed = validate(complete)
    keys = ("offer_id", "seller", "amount_atomic", "delivery_window_seconds", "expiry", "payload_hash")
    require(integer(now) and query.matches(proposed, now), "ineligible")
    require(all(type(card[k]) is type(proposed[k]) and card[k] == proposed[k] for k in keys),
            "changed terms")
    require("title" not in card or card["title"] == proposed["title"], "title changed")
    return dict(**SCOPE, offer_id=proposed["offer_id"], provider=proposed["seller"],
                if_hash=proposed["payload_hash"], dry_run=True)


def check(current, constraint, now, *, eligible):
    """Compare with the simulator's authoritative state at commit. No persistent write."""
    exact = validate(current)
    expected = dict(**SCOPE, offer_id=exact["offer_id"], provider=exact["seller"],
                    if_hash=exact["payload_hash"], dry_run=True)
    if (not integer(now) or not isinstance(constraint, dict) or set(constraint) != set(expected)
            or any(type(constraint[k]) is not type(v) or constraint[k] != v
                   for k, v in expected.items() if k != "if_hash")):
        reason = "scope_mismatch"
    elif constraint["if_hash"] != exact["payload_hash"]:
        reason = "revision_changed"
    elif now >= exact["expiry"]:
        reason = "expired"
    elif eligible is not True:
        reason = "not_eligible"
    else:
        reason = "simulated_match"
    return dict(reason=reason, retry=False, authorizes_payment=False, reserves_work=False)
