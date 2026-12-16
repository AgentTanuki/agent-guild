"""Offline bounds for award counts in one reporting window. Standard library only.

Input is a caller-verified projection of award events and complete candidate
sets. No network, transaction construction, trust decisions or attribution.
See verifiers/award-windows/README.md for the assumptions and limits.
"""
import json
import re
import sys

_LIMIT = 131072
_MAX_ROWS = 512
_MAX_RANK = 64
_WORD = re.compile(r"[a-z][a-z0-9_]{0,30}\Z", re.ASCII)


class _Stop(ValueError):
    pass


def _need(ok, reason="invalid_input"):
    if not ok:
        raise _Stop(reason)


def _number(n, least=1, highest=2**53-1):
    _need(type(n) is int and least <= n <= highest)
    return n


def _name(s):
    _need(type(s) is str and _WORD.fullmatch(s))
    return s


def _capacity(groups, allowed):
    """Maximum number of slots matchable to a subset of distinct submission positions."""
    owner = {}

    def insert(slot, visited):
        for pos in groups[slot]:
            if pos in visited or not allowed(pos):
                continue
            visited.add(pos)
            if pos not in owner or insert(owner[pos], visited):
                owner[pos] = slot
                return True
        return False

    return sum(insert(i, set()) for i in range(len(groups)))


def _bounds(groups, through):
    n = len(groups)
    _need(_capacity(groups, lambda pos: True) == n, "incompatible_candidates")
    early = _capacity(groups, lambda pos: pos <= through)
    late = _capacity(groups, lambda pos: pos > through)
    # A maximum matching on either side can be extended to a full one by
    # augmenting paths, preserving every already matched right-hand vertex.
    return n - late, early


def _collect(rows):
    _need(type(rows) is list and len(rows) <= _MAX_ROWS)
    observed, slots, clocks = {}, {}, {}
    for row in rows:
        _need(type(row) is dict and set(row) == {"task", "rank", "event", "at", "positions"})
        task = _name(row["task"])
        rank = _number(row["rank"], highest=_MAX_RANK)
        event = _name(row["event"])
        at = _number(row["at"], 0)
        raw = row["positions"]
        _need(type(raw) is list and 0 < len(raw) <= _MAX_RANK, "incomplete_candidates")
        positions = tuple(sorted(_number(p) for p in raw))
        _need(len(set(positions)) == len(raw), "repeated_candidate")
        value = task, rank, at, positions
        _need(observed.setdefault(event, value) == value, "event_conflict")
        _need(slots.setdefault((task, rank), event) == event, "rank_conflict")
        _need(clocks.setdefault(task, at) == at, "time_conflict")
    tasks = {}
    for task, rank, at, positions in observed.values():
        tasks.setdefault(task, {})[rank] = positions
    return observed, tasks, clocks


def review(data):
    """The only conclusions concern a count. Every result holds all actions."""
    out = dict(authorized_actions=[], decision="hold", assignment_proven=False,
               payment_proven=False, evidence_verified=False)
    try:
        _need(type(data) is dict and set(data) == {
            "version", "window", "through", "min_awards", "complete", "awards"})
        _number(data["version"], highest=1)
        w = data["window"]
        _need(type(w) is list and len(w) == 2 and _number(w[0], 0) < _number(w[1]))
        through = _number(data["through"])
        threshold = _number(data["min_awards"])
        complete = data["complete"]
        _need(type(complete) is bool)
        observed, tasks, clocks = _collect(data["awards"])
        low = high = inside = uncertain = 0
        for task in sorted(tasks):
            candidates = tasks[task]
            if complete:
                _need(max(candidates) == len(candidates), "missing_rank")
            groups = [candidates[k] for k in sorted(candidates)]
            lo, hi = _bounds(groups, through)
            if w[0] <= clocks[task] < w[1]:
                low += lo
                high += hi
                inside += len(groups)
                uncertain += sum(len(options) > 1 for options in groups)
        # Additional events can increase the lower bound. The total upper
        # bound is unavailable for a partial observation.
        if low >= threshold:
            status = "met"
        elif complete and high < threshold:
            status = "below"
        else:
            status = "unresolved"
        return dict(out, reason="conditional_count", threshold=status, lower=low,
                    upper=high if complete else None, observed_upper=high,
                    in_window=inside, multi_candidate_slots=uncertain,
                    unique_awards=len(observed), repeated_observations=len(data["awards"])-len(observed))
    except _Stop as e:
        return dict(out, reason=str(e), threshold="unresolved")
    except (ValueError, TypeError, OverflowError, RecursionError):
        return dict(out, reason="invalid_input", threshold="unresolved")


def _object(pairs):
    value = dict(pairs)
    _need(len(value) == len(pairs), "duplicate_json_field")
    return value


def read(raw):
    """Bounded UTF-8 JSON. No unknown fields. Errors omit the input."""
    try:
        _need(type(raw) is bytes and 0 < len(raw) <= _LIMIT)
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (ValueError, TypeError, OverflowError, RecursionError):
        data = None
    return review(data)


if __name__ == "__main__":
    result = read(sys.stdin.buffer.read(_LIMIT+1)) if len(sys.argv) == 1 else review(None)
    print(json.dumps(result, sort_keys=True))
    sys.exit(0 if result["reason"] == "conditional_count" else 1)
