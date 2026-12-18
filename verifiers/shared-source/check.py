"""Do both orders draw positive units from this transfer?

Free offline arithmetic on a complete, unrestricted integer transportation
table. The caller verifies facts, scope, authority and freshness. No I/O
except a single bounded JSON request on stdin and a JSON result on stdout.
"""
import hashlib
import json
import re
import sys

PROTOCOL = "agent-guild/shared-source/v1"
LIMIT = 131072
FLAGS = {"payment_authorized": False, "retry_authorized": False, "action": "hold"}
YES, NO, OPEN = "forced_shared", "cannot_share", "unresolved"


class Refused(ValueError):
    pass


def check(condition, reason="invalid_input"):
    if not condition:
        raise Refused(reason)


def hashed(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=True,
                     separators=(",", ":")).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def identifier(v):
    return type(v) is str and re.fullmatch(r"[A-Z][A-Z0-9]{0,7}", v) is not None


def units(v):
    check(type(v) is str and re.fullmatch(r"0|[1-9][0-9]{0,77}", v))
    return int(v)


def margins(v, minimum):
    check(type(v) is dict and minimum <= len(v) <= 128 and all(map(identifier, v)))
    return {k: units(n) for k, n in v.items()}


def request(doc):
    check(type(doc) is dict and set(doc) == {"question", "reports"})
    q, reports = doc["question"], doc["reports"]
    check(type(q) is dict and set(q) == {
        "model", "batch_sha256", "orders", "transfers", "source", "pair"})
    check(q["model"] == "complete_integer_split" and
          type(q["batch_sha256"]) is str and re.fullmatch("[a-f0-9]{64}", q["batch_sha256"]))
    orders, transfers = margins(q["orders"], 2), margins(q["transfers"], 1)
    source, raw_pair = q["source"], q["pair"]
    check(identifier(source) and source in transfers and type(raw_pair) is list
          and len(raw_pair) == 2 and all(map(identifier, raw_pair))
          and len(set(raw_pair)) == 2 and set(raw_pair) <= orders.keys())
    check(sum(orders.values()) == sum(transfers.values()), "unbalanced_totals")
    check(type(reports) is list and len(reports) <= 512)
    pair = sorted(raw_pair)
    question = hashed({"protocol": PROTOCOL, "question": dict(q, pair=pair)})
    return orders, transfers[source], pair, question, reports


def limits(orders, total, question, reports):
    # A possible column has one integer value per row, and sums to total.
    bounds = {k: (0, min(total, v)) for k, v in orders.items()}
    for item in reports:
        check(type(item) is dict and set(item) in (
            {"question_sha256", "order", "units"},
            {"question_sha256", "order", "positive"}))
        check(item["question_sha256"] == question, "different_question")
        name = item["order"]
        check(identifier(name) and name in bounds)
        low, high = bounds[name]
        if "units" in item:
            n = units(item["units"])
            low, high = max(low, n), min(high, n)
        else:
            check(type(item["positive"]) is bool)
            if item["positive"]:
                low = max(low, 1)
            else:
                high = min(high, 0)
        check(low <= high, "inconsistent_reports")
        bounds[name] = low, high
    sum_low = sum(x for x, _ in bounds.values())
    sum_high = sum(y for _, y in bounds.values())
    check(sum_low <= total <= sum_high, "inconsistent_reports")
    return bounds, sum_low, sum_high


def exact_bounds(box, total, sum_low, sum_high):
    low, high = box
    return max(low, total - (sum_high - high)), min(high, total - (sum_low - low))


def classify(a, b, total, sum_low, sum_high):
    # All feasible tables satisfy both positivity requirements only if both
    # minima are positive. Existence requires the two raised floors together.
    if min(exact_bounds(a, total, sum_low, sum_high)[0],
           exact_bounds(b, total, sum_low, sum_high)[0]) >= 1:
        return YES
    raised = sum_low + int(a[0] == 0) + int(b[0] == 0)
    if min(a[1], b[1]) < 1 or raised > total:
        return NO
    return OPEN


def branches(a, b, total, sum_low, sum_high):
    """Decision for each feasible exact amount in a, compressed into ranges."""
    start, end = exact_bounds(a, total, sum_low, sum_high)
    other_low = sum_low - a[0] - b[0]
    other_high = sum_high - a[1] - b[1]
    # At a=x, b lies in [max(b_low,total-x-other_high),
    #                   min(b_high,total-x-other_low)].
    # Positive status can change only at these integer breakpoints.
    cuts = sorted({start, end + 1} | {
        x for x in (1, total - other_high, total - other_low) if start < x <= end})
    result = []
    for left, right in zip(cuts, cuts[1:]):
        decision = classify((left, left), b, total,
                            other_low + b[0] + left, other_high + b[1] + left)
        if result and result[-1]["decision"] == decision:
            result[-1]["through"] = str(right - 1)
        else:
            result.append({"from": str(left), "through": str(right - 1),
                           "decision": decision})
    return result


def solve(doc):
    orders, total, pair, question, reports = request(doc)
    bounds, low, high = limits(orders, total, question, reports)
    a, b = pair
    outcome = classify(bounds[a], bounds[b], total, low, high)
    intervals = {k: exact_bounds(bounds[k], total, low, high) for k in pair}
    probes = []
    plans = {}
    if outcome == OPEN:
        for k, other in ((a, b), (b, a)):
            if intervals[k][0] == 0:
                probes.append(k)
            if intervals[k][0] < intervals[k][1]:
                plan = branches(bounds[k], bounds[other], total, low, high)
                for item in plan:
                    if item["decision"] == OPEN:
                        item["ask_positive"] = other
                plans[k] = plan
    state = {k: [str(lo), str(hi)] for k, (lo, hi) in bounds.items()}
    return dict(FLAGS, protocol=PROTOCOL, decision=outcome,
                question_sha256=question,
                constraints_sha256=hashed({"question_sha256": question, "limits": state}),
                feasible={k: list(map(str, v)) for k, v in intervals.items()},
                positive_probes=probes, max_positive_probes=len(probes),
                if_exact=plans)


def distinct(pairs):
    obj = {}
    for k, v in pairs:
        check(k not in obj)
        obj[k] = v
    return obj


def refuse_number(_):
    raise Refused("invalid_input")


def evaluate(data):
    try:
        check(type(data) is bytes and 0 < len(data) <= LIMIT)
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=distinct,
                         parse_int=refuse_number, parse_float=refuse_number,
                         parse_constant=refuse_number)
        return solve(obj)
    except (RecursionError, ValueError, TypeError, OverflowError) as error:
        reason = str(error) if isinstance(error, Refused) else "invalid_input"
        return dict(FLAGS, protocol=PROTOCOL, decision="rejected", reason=reason)


if __name__ == "__main__":
    answer = evaluate(sys.stdin.buffer.read(LIMIT + 1))
    print(json.dumps(answer, sort_keys=True, separators=(",", ":")))
    sys.exit(2 if answer["decision"] == "rejected" else 0)
