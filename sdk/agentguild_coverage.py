"""Count pre-checked transfers with useful HTTP evidence. Local only, Python 3.10+.

Input must come from the caller's own verified joins. See docs/DELIVERY_COVERAGE.md.
No network, wallet, publisher selection, price, payment decision or file writes.
"""
import argparse
from collections import Counter
from datetime import datetime, timedelta
import json
import re
import sys

MAX_SIZE = 2_097_152
ROLES = ("outside", "commissioned", "monitor", "seller_test", "unknown")
SCOPES = ("before_content_decoding", "after_content_decoding", "unspecified", "incomplete")
ZERO = "0" * 64
MAX_INT = 2**53 - 1


def _require(ok):
    if not ok:
        raise ValueError("invalid input")


def _number(n, minimum=1, maximum=MAX_INT):
    _require(type(n) is int and minimum <= n <= maximum)
    return n


def _time(s):
    _require(type(s) is str and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", s))
    return datetime.fromisoformat(s[:-1] + "+00:00")


def _chain(s):
    _require(type(s) is str and re.fullmatch(r"eip155:[1-9][0-9]{0,14}", s))


def _keys(obj, names):
    _require(type(obj) is dict and set(obj) == set(names.split()))


def _coordinate(b, height):
    _require(type(b) is dict and b["number"] == hex(height))
    for k in ("hash", "parentHash"):
        _require(type(b[k]) is str and re.fullmatch("0x[0-9a-f]{64}", b[k]) and b[k] != "0x" + ZERO)
    _require(b["hash"] != b["parentHash"] and type(b["timestamp"]) is str
             and re.fullmatch("0x[1-9a-f][0-9a-f]{0,12}", b["timestamp"]))
    return int(b["timestamp"], 16), b["hash"], b["parentHash"]


def block_window(read_a, read_b, *, lower, upper, start, end):
    """Locate [start,end) on a strictly increasing chain using two trusted readers.

    Bounds are inclusive, positive finalized heights. Times are UTC epoch seconds.
    The caller supplies both read-only functions and verifies chain ID and finality.
    Responses never supply a URL or a new height to query. Raises on disagreement.
    """
    _require(_number(lower) < _number(upper) and _number(start) < _number(end))
    _require(callable(read_a) and callable(read_b) and read_a is not read_b)
    cache = {}

    def header(n):
        if n not in cache:
            a = _coordinate(read_a(n), n)
            _require(a == _coordinate(read_b(n), n))
            cache[n] = a
        return cache[n]

    def locate(t):
        lo, hi = lower, upper
        _require(header(lo)[0] < t <= header(hi)[0])
        # A previously saved pair of adjacent headers at each edge is enough
        # for offline replay. Wider brackets get a binary search.
        if header(lo + 1)[0] >= t:
            hi = lo + 1
        elif header(hi - 1)[0] < t:
            lo = hi - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if header(mid)[0] < t:
                lo = mid
            else:
                hi = mid
        prev, found = header(lo), header(hi)
        _require(prev[0] < t <= found[0] and prev[1] == found[2])
        return dict(number=hi, timestamp=found[0], hash=found[1],
                    previous_timestamp=prev[0], previous_hash=prev[1])

    left, right = locate(start), locate(end)
    seen = sorted(cache)
    _require(all(header(a)[0] < header(b)[0] and
                 (b != a + 1 or header(b)[2] == header(a)[1]) for a, b in zip(seen, seen[1:])))
    _require(len({x[1] for x in cache.values()}) == len(cache))
    return dict(first_inclusive=left, stop_exclusive=right, convention="[start,end)",
                heights=right["number"] - left["number"], checked_per_source=len(cache))


def _valid_row(r):
    _keys(r, "chain tx payer recipient endpoint settled role http")
    _chain(r["chain"])
    for field in ("tx", "payer", "recipient", "endpoint"):
        _number(r[field])
    _require(r["role"] in ROLES)
    _time(r["settled"])
    h = r["http"]
    if h is None:
        return
    _keys(h, "at status bytes sha256 scope")
    if h["at"] is not None:
        _time(h["at"])
    _number(h["status"], 100, 599)
    if h["bytes"] is not None:
        _number(h["bytes"], 0)
    _require(h["scope"] in SCOPES)
    digest = h["sha256"]
    _require(digest is None or (type(digest) is str and re.fullmatch("[a-f0-9]{64}", digest)
                                and digest != ZERO))
    _require(h["scope"] != "incomplete" or digest is None)


def count(rows, *, buyers, chain, end, days):
    """Summarize one cohort. Local positive integers stand for private identifiers."""
    _chain(chain)
    _require(type(rows) is list and len(rows) <= 4096 and type(buyers) is list
             and 1 <= len(buyers) <= 256)
    excluded = {_number(i) for i in buyers}
    _require(len(excluded) == len(buyers))
    cutoff = _time(end)
    start = cutoff - timedelta(days=_number(days, 1, 7))
    seen, recipients, monitors, seller_tests = set(), set(), set(), set()
    selected = []
    for r in rows:
        _valid_row(r)
        key = (r["chain"], r["tx"])
        _require(key not in seen)
        seen.add(key)
        if r["chain"] == chain:
            selected.append(r)
            recipients.add(r["recipient"])
            if r["role"] == "monitor":
                monitors.add(r["payer"])
            if r["role"] == "seller_test":
                seller_tests.add(r["payer"])
    # Disjoint counts. Restrict settlement time first, then assess evidence.
    n = dict.fromkeys(("before_window from_end no_http undated_http http_outside_window "
                       "incomplete_body full_digest").split(), 0)
    roles = dict.fromkeys(ROLES, 0)
    # Additional cuts overlap. They describe evidence, never an invoice.
    detail = dict.fromkeys(("buyer other_payer other_with_role other_with_role_and_scope "
                            "outside_only payer_in_recipient_set payer_in_monitor_set").split(), 0)
    statuses, endpoints = Counter(), set()
    for r in selected:
        paid, h = _time(r["settled"]), r["http"]
        if paid < start:
            n["before_window"] += 1
        elif paid >= cutoff:
            n["from_end"] += 1
        elif h is None:
            n["no_http"] += 1
        elif h["at"] is None:
            n["undated_http"] += 1
        elif not start <= _time(h["at"]) < cutoff:
            n["http_outside_window"] += 1
        elif h["sha256"] is None or h["bytes"] is None:
            n["incomplete_body"] += 1
        else:
            n["full_digest"] += 1
            role, payer = r["role"], r["payer"]
            roles[role] += 1
            statuses[str(h["status"])] += 1
            detail["payer_in_recipient_set"] += int(payer in recipients)
            detail["payer_in_monitor_set"] += int(payer in monitors)
            if payer in excluded:
                detail["buyer"] += 1
                continue
            detail["other_payer"] += 1
            if role == "unknown":
                continue
            detail["other_with_role"] += 1
            if h["scope"] == "unspecified":
                continue
            detail["other_with_role_and_scope"] += 1
            endpoints.add(r["endpoint"])
            if (role == "outside" and payer not in recipients and payer not in monitors
                    and payer not in seller_tests):
                detail["outside_only"] += 1
    return dict(contract="agent-guild/delivery-coverage/v1", chain=chain, end=end,
                start=start.isoformat().replace("+00:00", "Z"), convention="[start,end)",
                input_settlements=len(rows), other_chains=len(rows) - len(selected),
                chain_settlements=len(selected),
                settled_in_window=len(selected) - n["before_window"] - n["from_end"],
                partition=n, roles_with_full_digest=roles, statuses_with_full_digest=dict(statuses),
                full_digest_filters=detail, distinct_other_endpoints_with_role_and_scope=len(endpoints),
                authorizes_payment=False, independent_payers_verified=False,
                verifies_delivery=False, verifies_settlement=False, population_estimate=False)


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def read_local(raw, *, chain, end, days):
    try:
        _require(type(raw) is bytes and 0 < len(raw) <= MAX_SIZE)
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _keys(data, "buyers rows")
        return count(data["rows"], buyers=data["buyers"], chain=chain, end=end, days=days)
    except (KeyError, ValueError, OverflowError, RecursionError, TypeError):
        return dict(error="invalid_sample", authorizes_payment=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chain", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--days", required=True, type=int)
    opts = parser.parse_args()
    result = read_local(sys.stdin.buffer.read(MAX_SIZE + 1), **vars(opts))
    print(json.dumps(result, sort_keys=True))
    sys.exit(int("error" in result))
