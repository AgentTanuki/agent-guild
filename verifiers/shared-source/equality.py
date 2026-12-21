"""Local disclosure screen for 'Did A and B receive equal amounts from Y?'

Exact integer supports, including gaps. No observations are requested or sent.
"""
import importlib.util
import json
from pathlib import Path
import sys

_SPEC = importlib.util.spec_from_file_location("local_shared_source", Path(__file__).with_name("check.py"))
base = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(base)
PROTOCOL = "agent-guild/shared-source-equality/v1"
FLAGS = dict(base.FLAGS, disclosure_authorized=False, protocol=PROTOCOL, predicate="equal_units")


def _ceil_half(n):
    return -((-n) // 2)


def _run(low, high, step=1):
    if low > high:
        return []
    return [dict(first=str(low), last=str(high), step=str(step if low < high else 1))]


def _merge(segments):
    # Disjunction of the two strict orderings. The projection of each
    # ordering is a single closed integer interval or empty.
    return [x for a, b in base._interval_union((a, b) for a, b in segments if a <= b)
            for x in _run(int(a), int(b))]


def _other_values(original, pieces):
    """Return every excluded value, with long alternating gaps compressed."""
    first, last = original
    lost = []
    for piece in pieces:
        low, high, step = (int(piece[k]) for k in ("first", "last", "step"))
        base.check(first <= low <= high <= last and step in (1, 2))
        lost.extend(_run(first, low - 1))
        if step == 2:
            lost.extend(_run(low + 1, high - 1, 2))
        first = high + 1
    lost.extend(_run(first, last))
    return lost


def _less_sums(a, b):
    """All possible x+y when x is from a, y from b and x<y."""
    if a[0] >= b[1]:
        return []
    return [(a[0] + max(b[0], a[0] + 1), b[1] + min(a[1], b[1] - 1))]


def _unequal_first(a, b, lower, upper):
    # permitted pair sum is [lower,upper]. At fixed x the remaining
    # partner value must be either at least x+1 or at most x-1.
    low, high = max(a[0], lower - b[1]), min(a[1], upper - b[0])
    return _merge([(low, min(high, b[1] - 1, (upper - 1) // 2)),
                   (max(low, b[0] + 1, _ceil_half(lower + 1)), high)])


def branches(bounds, total, pair):
    """Return exact per-row progressions with O(rows) integer operations."""
    u, v = pair
    a, b = bounds[u], bounds[v]
    rest = {k: value for k, value in bounds.items() if k not in pair}
    low = sum(x for x, _ in rest.values())
    high = sum(y for _, y in rest.values())
    first, last = max(a[0], b[0]), min(a[1], b[1])
    x = _run(max(first, _ceil_half(total - high)), min(last, (total - low) // 2))
    yes = {u: x, v: x} if x else {}
    sums = _less_sums(a, b) + _less_sums(b, a)
    left = _unequal_first(a, b, total - high, total - low)
    right = _unequal_first(b, a, total - high, total - low)
    base.check(bool(left) == bool(right))
    no = {u: left, v: right} if left else {}
    for k, (start, end) in rest.items():
        # w is the sum of the rows other than A, B and the bystander k.
        lo, hi = low - start, high - end
        if yes:
            # t = total - 2*x - w. Adjacent choices of x shift the
            # interval by 2. If w is fixed, retain exactly one parity.
            l = max(start, total - 2 * last - hi)
            h = min(end, total - 2 * first - lo)
            if hi == lo:
                l += (total - lo - l) % 2
                h -= (total - lo - h) % 2
            yes[k] = _run(l, h, 2 if hi == lo else 1)
            base.check(bool(yes[k]))
        if no:
            no[k] = _merge((max(start, total - hi - upper),
                            min(end, total - lo - lower)) for lower, upper in sums)
            base.check(bool(no[k]))
    base.check(bool(yes or no))
    return {"yes": yes, "no": no}


def other_total(bounds, total, pair):
    """Test exactly which entire bystander vectors can be ruled out.

    Once a feasible bystander vector is fixed, A and B see it only
    through its sum. All other rows together can contribute any integer
    between their summed lower and upper bounds.
    """
    rest = [box for k, box in bounds.items() if k not in pair]
    if not rest:
        return None
    low = sum(x for x, _ in rest)
    high = sum(y for _, y in rest)
    a, b = (bounds[k] for k in pair)
    prior = max(low, total - a[1] - b[1]), min(high, total - a[0] - b[0])
    combined = branches({"A": a, "B": b, "Z": (low, high)}, total, ("A", "B"))
    result = {}
    for name, values in combined.items():
        if not values:
            result[name] = {"feasible": False}
        else:
            after = values["Z"]
            result[name] = dict(feasible=True, possible=after, excluded=_other_values(prior, after))
    return dict(before=_run(*prior), branches=result)


def preview(doc):
    orders, total, pair, original_question, reports = base.request(doc)
    question = base.hashed(dict(protocol=PROTOCOL, base_question=original_question))
    bounds, low, high = base.limits(orders, total, question, reports)
    prior = {k: base.exact_bounds(box, total, low, high) for k, box in bounds.items()}
    outcomes, affected = {}, set()
    for name, support in branches(bounds, total, pair).items():
        if not support:
            outcomes[name] = {"feasible": False}
            continue
        removed = {k: _other_values(prior[k], pieces) for k, pieces in support.items()}
        changed = sorted(k for k in removed if removed[k])
        other = sorted(set(changed).difference(pair))
        fixed = sorted(k for k in changed if len(support[k]) == 1 and
                       support[k][0]["first"] == support[k][0]["last"])
        affected.update(other)
        outcomes[name] = dict(feasible=True, possible=support, excluded=removed,
                              narrowed=changed, newly_fixed=fixed, other_orders_narrowed=other)
    combined = other_total(bounds, total, pair)
    joint = bool(combined and any(b.get("excluded") for b in combined["branches"].values()))
    base.check(not affected or joint)
    return dict(FLAGS, question_sha256=question,
                constraints_sha256=base.hashed({"question_sha256": question,
                    "limits": {k: [str(x), str(y)] for k, (x, y) in bounds.items()}}),
                source=doc["question"]["source"], ordered_pair=pair,
                before={k: _run(*v) for k, v in prior.items()}, branches=outcomes,
                other_orders_at_risk=sorted(affected),
                other_orders_combined=combined, joint_only=joint and not affected,
                decision="withhold_before_asking" if joint else "review_required",
                scope="possible_values_in_selected_column")


def evaluate(data):
    try:
        base.check(type(data) is bytes and 0 < len(data) <= base.LIMIT)
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=base.distinct,
                         parse_int=base.refuse_number, parse_float=base.refuse_number,
                         parse_constant=base.refuse_number)
        return preview(doc)
    except (RecursionError, ValueError, TypeError, OverflowError) as exc:
        reason = str(exc) if isinstance(exc, base.Refused) else "invalid_input"
        return dict(FLAGS, decision="rejected", reason=reason)


if __name__ == "__main__":
    answer = evaluate(sys.stdin.buffer.read(base.LIMIT + 1) if len(sys.argv) == 1 else b"")
    print(json.dumps(answer, sort_keys=True, separators=(",", ":")))
    sys.exit(2 if answer["decision"] == "rejected" else 0)
