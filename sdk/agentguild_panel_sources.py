"""Plan the next source request for one group reviewing the same claim.

Python 3.10+, standard library. Supply local integer labels assigned by the
coordinator. Only include evidence already screened as supporting this claim.
No fetching, billing, voting, authorship or independence check.
"""
import json

VERSION = "agent-guild/panel-sources/v1"


class InvalidPanel(ValueError):
    """Keep the review open. An invalid input provides no result."""


def _need(ok):
    if not ok:
        raise InvalidPanel("invalid panel data")


def _pairs(items):
    out = dict(items)
    _need(len(out) == len(items))
    return out


def _bad_number(_):
    raise InvalidPanel("integer required")


def _label(n):
    return type(n) is int and 1 <= n <= 65535


def _read(raw):
    _need(type(raw) is bytes and 0 < len(raw) <= 65536)
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                          parse_float=_bad_number, parse_constant=_bad_number)
    except (ValueError, RecursionError):
        raise InvalidPanel("invalid panel encoding") from None
    _need(type(data) is dict and set(data) == {"version", "required", "rows"})
    _need(data["version"] == VERSION)
    required, rows = data["required"], data["rows"]
    _need(_label(required) and required <= 32)
    _need(type(rows) is list and 1 <= len(rows) <= 32)
    links = {}
    for row in rows:
        _need(type(row) is dict and set(row) == {"worker", "sources"})
        worker, sources = row["worker"], row["sources"]
        _need(_label(worker) and worker not in links)
        _need(type(sources) is list and len(sources) <= 256 and all(map(_label, sources)))
        links[worker] = tuple(sorted(set(sources)))
    _need(len(set().union(*links.values())) <= 256)
    return required, dict(sorted(links.items()))


def _match(links, omit=None):
    """Match distinct pairs and find all workers that can be left unpaired."""
    owners = {}

    def assign(worker, seen):
        for source in links[worker]:
            if source == omit or source in seen:
                continue
            seen.add(source)
            if source not in owners or assign(owners[source], seen):
                owners[source] = worker
                return True
        return False

    for worker in links:
        assign(worker, set())

    # Alternating paths start at an unpaired worker. Reversing one can
    # free its last worker without reducing the number of matched pairs.
    reachable = set(links) - set(owners.values())
    stack = sorted(reachable)
    while stack:
        for source in links[stack.pop()]:
            if source == omit:
                continue
            other = owners[source]  # A free source would extend the matching.
            if other not in reachable:
                reachable.add(other)
                stack.append(other)
    return owners, reachable


def assess(raw):
    """Return a local plan for one claim. No task or source is contacted."""
    required, links = _read(raw)
    matched, freeable = _match(links)
    count = len(matched)
    floor = count
    critical = []
    options = set(links)
    if count <= required:
        # Losing a source outside this matching cannot lower the count.
        # Removing one inside it can cost at most one pair.
        for source in sorted(matched):
            remaining, available = _match(links, omit=source)
            floor = min(floor, len(remaining))
            if len(remaining) < required and count == required:
                critical.append(source)
                options.intersection_update(available)
    else:
        # Give the exact floor, even when the loss cannot affect the target.
        if any(len(_match(links, omit=s)[0]) < count for s in matched):
            floor = count - 1

    if not critical:
        options.clear()
    if count < required:
        action = "more_support_needed"
    elif critical:
        action = "ask_one_existing_worker" if options else "no_single_existing_worker_repair"
    else:
        action = "no_gap_under_one_source_loss"

    # A cover of every edge, as small as the displayed matching, lets
    # another reader check optimality with a single pass over the graph.
    cover = {"workers": sorted(set(links) - freeable),
             "sources": sorted({s for w in freeable for s in links[w]})}
    return {
        "version": VERSION, "action": action, "required": required,
        "matched": count, "pairs": sorted([w, s] for s, w in matched.items()),
        "cover": cover, "missing_now": max(0, required - count),
        "minimum_after_one_source_loss": floor,
        "sources_that_break_met_target": critical,
        "one_new_source_options": sorted(options),
        "additional_fresh_pairs_if_only_adding_workers": (
            required - count + 1 if floor < required else 0),
        "supports_claim_verified": False, "independence_verified": False,
        "authorizes_contact": False, "authorizes_payment": False,
    }
