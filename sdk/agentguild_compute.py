"""Screen one Lium public inventory file for a single-node job. Python 3.10+.

Caller supplies both the feed bytes and an independent policy and UTC clock.
No network, storage, templates, payments, rentals, credentials or AG calls.
A result describes a listing and never grants authority to use it. See
docs/COMPUTE_BUDGET.md for pricing scope and expiry assumptions.
"""
from collections import Counter
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import re
import sys

VERSION = "agent-guild/compute-screen/v1"
SOURCE = "https://lium.io/api/public/v1/nodes"
MAX_BYTES = 4 * 1024 * 1024
MAX_NODES = 4096
TIERS = ("secure", "spot", "flex")
# Do not reflect arbitrary text from a public listing.
NODE = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
MODEL = r"[a-zA-Z0-9][a-zA-Z0-9 ./()+_-]{0,95}"
UTC = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)"
DIGEST = r"[0-9a-f]{64}"


def _need(condition, detail):
    if not condition:
        raise ValueError(detail)


def _string(s, pattern):
    return type(s) is str and re.fullmatch(pattern, s) is not None


def _num(n, limit, low=1):
    return type(n) is int and low <= n <= limit


def _reject(_):
    raise ValueError("invalid JSON number")


def _pairs(pairs):
    row = dict(pairs)
    _need(len(row) == len(pairs), "duplicate JSON key")
    return row


def _parse(data, limit):
    _need(type(data) is bytes and 0 < len(data) <= limit, "input size")
    try:
        return json.loads(data.decode("utf-8"), parse_float=Decimal,
                          parse_constant=_reject, object_pairs_hook=_pairs)
    except (ArithmeticError, RecursionError, ValueError) as error:
        raise ValueError("invalid JSON") from error


def _ts(s):
    _need(_string(s, UTC), "expected RFC 3339 UTC timestamp")
    # Python 3.10 accepts only three or six fractional digits here.
    base = s[:-1] if s.endswith("Z") else s[:-6]
    whole, _, fraction = base.partition(".")
    return datetime.fromisoformat(whole + "." + fraction.ljust(6, "0") + "+00:00")


def _hash(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _rate(value):
    # Use the exact ratio, independent of the local decimal rounding context.
    if type(value) is int:
        _need(_num(value, 1_000_000), "invalid price")
        return value * 1_000_000
    _need(type(value) is Decimal and value.is_finite() and value > 0, "invalid price")
    _, digits, exponent = value.as_tuple()
    _need(len(digits) <= 24 and -24 <= exponent <= 6, "invalid price")
    top, bottom = value.as_integer_ratio()
    cost, remainder = divmod(top * 1_000_000, bottom)
    _need(not remainder and _num(cost, 10**12), "price must be whole millionths of USD")
    return cost


def _policy(p):
    keys = {"models", "tiers", "gpu_count", "max_billed_seconds", "budget_usd_micros",
            "reserved_usd_micros", "feed_ttl_seconds", "verification_ttl_seconds"}
    _need(type(p) is dict and set(p) == keys, "unexpected policy fields")
    for key, maximum, valid in (
            ("models", 64, lambda m: _string(m, MODEL) and m.strip() == m),
            ("tiers", len(TIERS), lambda t: type(t) is str and t in TIERS)):
        values = p[key]
        _need(type(values) is list and 1 <= len(values) <= maximum and
              all(valid(v) for v in values) and len(set(values)) == len(values), "invalid choices")
    _need(_num(p["gpu_count"], 1024) and _num(p["max_billed_seconds"], 31_536_000)
          and _num(p["budget_usd_micros"], 10**14)
          and _num(p["reserved_usd_micros"], p["budget_usd_micros"], 0)
          and _num(p["feed_ttl_seconds"], 86_400)
          and _num(p["verification_ttl_seconds"], 31_536_000), "invalid policy bounds")
    return {**p, "models": sorted(p["models"]), "tiers": sorted(p["tiers"])}


def _pin(pin):
    _need(type(pin) is dict and set(pin) == {"node", "terms_sha256", "snapshot_at"} and
          _string(pin["node"], NODE) and _string(pin["terms_sha256"], DIGEST), "invalid pin")
    return _ts(pin["snapshot_at"])


def _slot(node, policy, generated, now, policy_digest):
    model, tier = node.get("gpu_model"), node.get("tier")
    units = node.get("gpu_count")
    free = node.get("available_gpu_count")
    minimum = node.get("min_rentable_gpu_count")
    country, link = node.get("country_code"), node.get("gpu_interconnect")
    _need(_string(model, MODEL) and model.strip() == model and tier in TIERS and
          type(node.get("available_now")) is bool and _num(units, 1024) and
          _num(free, units, 0) and _num(minimum, units) and
          _num(node.get("gpu_memory_gb"), 65_536) and
          (country in (None, "") or _string(country, r"[A-Z]{2}")) and
          link in (None, "nvlink", "pcie"), "incomplete or invalid node")
    rate = _rate(node.get("price_per_gpu_hour"))
    if node.get("price_per_node_hour") is not None:
        _need(_rate(node["price_per_node_hour"]) == units * rate, "conflicting rates")

    flags = []
    if model not in policy["models"]:
        flags.append("model_excluded")
    if tier not in policy["tiers"]:
        flags.append("tier_excluded")
    if not node["available_now"]:
        flags.append("not_available")
    if node["available_now"] and free < minimum:
        flags.append("stock_below_minimum")
    requested = policy["gpu_count"]
    if minimum > requested:
        flags.append("requires_larger_order")
    if free < requested:
        flags.append("insufficient_stock")
    try:
        verified = _ts(node.get("last_verified_at"))
    except ValueError:
        flags.append("verification_unknown")
    else:
        if verified > generated:
            flags.append("verification_after_snapshot")
        elif now - verified > timedelta(seconds=policy["verification_ttl_seconds"]):
            flags.append("verification_expired")
    # The illustrative minimum is never a request to upsize.
    quantity = max(requested, minimum)
    seconds = policy["max_billed_seconds"]
    base = (quantity * rate * seconds + 3599) // 3600
    _need(base <= 2**53 - 1, "amount exceeds interoperable JSON range")
    headroom = policy["budget_usd_micros"] - policy["reserved_usd_micros"] - base
    if headroom < 0:
        flags.append("over_budget")
    terms = dict(schema=VERSION, source=SOURCE, policy_sha256=policy_digest,
                 node=node["id"], gpu_model=model, gpu_count=units, tier=tier,
                 country_code=country or None, gpu_memory_gb=node["gpu_memory_gb"],
                 gpu_interconnect=link, min_rentable_gpu_count=minimum, unit_usd_micros_hour=rate)
    return dict(node=node["id"], tier=tier, model=model, available=free, minimum=minimum,
                unit_usd_micros_hour=rate, priced_count=quantity, compute_usd_micros=base,
                remaining_usd_micros=headroom, reasons=flags, terms_sha256=_hash(terms))


def screen(data, *, policy, now_utc, pin=None):
    """Inspect one read-only snapshot or recheck one previously pinned node.

    Return only unblocked entries in candidates. A pin restricts the answer to
    one ID, unchanged covered terms and policy, and a strictly newer snapshot.
    Unknown stock, stale evidence and excessive cost are grounds to hold.
    Invalid envelopes raise ValueError. Never auto-fallback to another listing.
    """
    p = _policy(policy)
    now = _ts(now_utc)
    when = _pin(pin) if pin is not None else None
    snapshot = _parse(data, MAX_BYTES)
    _need(type(snapshot) is dict and _num(snapshot.get("count"), MAX_NODES, 0) and
          type(snapshot.get("nodes")) is list and len(snapshot["nodes"]) == snapshot["count"],
          "inconsistent inventory size")
    generated = _ts(snapshot.get("generated_at"))
    rows = snapshot["nodes"]
    _need(all(type(n) is dict and _string(n.get("id"), NODE) for n in rows)
          and len(rows) == len({n["id"] for n in rows}), "invalid or ambiguous node id")
    clock = []
    if generated > now:
        clock.append("future_snapshot")
    if now - generated > timedelta(seconds=p["feed_ttl_seconds"]):
        clock.append("expired_snapshot")
    if pin is not None:
        if generated <= when:
            clock.append("no_newer_snapshot")
        rows = [n for n in rows if n["id"] == pin["node"]]
        if not rows:
            clock.append("pinned_node_missing")
    policy_digest = _hash(p)
    candidates, blocked = [], []
    reasons = Counter()
    for row in rows:
        try:
            item = _slot(row, p, generated, now, policy_digest)
        except ValueError:
            item = {"node": row["id"], "reasons": ["invalid_node"]}
        issues = item["reasons"]
        if pin is not None and item.get("terms_sha256") != pin["terms_sha256"]:
            issues.append("terms_changed")
        if clock or issues:
            reasons.update(issues)
            blocked.append(item)
        else:
            item["pin"] = dict(node=item["node"], terms_sha256=item["terms_sha256"],
                               snapshot_at=snapshot["generated_at"])
            candidates.append(item)
    candidates.sort(key=lambda item: (item["compute_usd_micros"], item["node"]))
    blocked.sort(key=lambda item: item["node"])
    return dict(schema=VERSION, source=SOURCE, snapshot_at=snapshot["generated_at"],
                snapshot_sha256=sha256(data).hexdigest(), checked_at=now_utc,
                policy_sha256=policy_digest, inventory_count=len(snapshot["nodes"]),
                mode="pinned" if pin is not None else "discovery", blockers=clock,
                state="compare_only" if candidates else "hold",
                candidates=candidates, blocked=blocked, node_issues=dict(sorted(reasons.items())),
                authorizes_payment=False, authorizes_replay=False, authorizes_rental=False,
                reservation_proven=False, total_cost_proven=False,
                limits="Compute-only estimate at the listed rate for the supplied seconds. "
                       "Recheck all terms and current capacity with the provider.")


def main(argv=None):
    """CLI reads the public inventory bytes from stdin. Policy and pin are inline JSON."""
    values = sys.argv[1:] if argv is None else argv
    try:
        _need(len(values) in (1, 2), "policy and optional pin required")
        policy = _parse(values[0].encode(), 8192)
        pin = _parse(values[1].encode(), 512) if len(values) == 2 else None
        _need(len(values) == 1 or pin is not None, "an explicit pin cannot be null")
        feed = sys.stdin.buffer.read(MAX_BYTES + 1)
        report = screen(feed, policy=policy, now_utc=datetime.now(timezone.utc).isoformat(), pin=pin)
    except (ValueError, OSError):
        print(json.dumps(dict(state="hold", error="invalid_input", authorizes_payment=False,
                              authorizes_replay=False, authorizes_rental=False)))
        return 2
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
