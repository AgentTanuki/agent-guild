"""Offline exposure check for workers sharing a Base USDC payer.

No network, credentials, signing, I/O or settlement. All outputs are conditional
on the caller's pinning of terms, allocation evidence, checkpoint and readers.
Supply normalized observations only from independently authenticated adapters.
"""
import hashlib
import json
import re

VERSION = "agent-guild/prize-coverage/v1"
NETWORK = "eip155:8453"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
MAX_BYTES = 262144
MAX_JOBS = 256
MAX_EVENTS = 128
MAX_PARTS = 512
MAX_UNITS = 2**256 - 1
ID = re.compile(r"[a-z][a-z0-9_-]{0,47}")
HASH = re.compile(r"0x[0-9a-f]{64}")
PIN = re.compile(r"[0-9a-f]{64}")
ADDRESS = re.compile(r"0x[0-9a-f]{40}")


class _Issue(Exception):
    pass


def _need(ok, why):
    if not ok:
        raise _Issue(why)


def _keys(v, names):
    _need(type(v) is dict and set(v) == set(names.split()), "fields")


def _match(pat, v, why):
    _need(type(v) is str and pat.fullmatch(v), why)


def _size(x, limit, minimum=0):
    _need(type(x) is list and minimum <= len(x) <= limit, "size")


def _integer(n, minimum=0):
    _need(type(n) is int and minimum <= n <= 2**53 - 1, "number")


def _units(s, minimum=0):
    _match(re.compile(r"(?:0|[1-9][0-9]{0,77})"), s, "units")
    n = int(s)
    _need(minimum <= n <= MAX_UNITS, "units")
    return n


def _address(s):
    _match(ADDRESS, s, "address")
    _need(s != "0x" + "0"*40, "address")


def _hash(s):
    _match(HASH, s, "reference")
    _need(s != "0x" + "0"*64, "reference")


def _pairs(pairs):
    out = {}
    for k, v in pairs:
        _need(k not in out, "duplicate_name")
        out[k] = v
    return out


def _reject(_):
    raise _Issue("number")


def _natural(s):
    _need(1 <= len(s) <= 16 and not s.startswith("-"), "number")
    n = int(s)
    _integer(n)
    return n


def encode(x):
    return json.dumps(x, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def _digest(x):
    return hashlib.sha256(encode(x)).hexdigest()


def commitment(case):
    """Compute from separately agreed records, never learn trust from an answer."""
    return _digest({"protocol": VERSION, "case": case})


def _identity(x):
    _hash(x["tx"])
    _integer(x["log"])
    return x["tx"], x["log"]


def _case(c, height):
    _keys(c, "network asset payer scope_sha256 from_block offer prior allocations")
    _need(c["network"] == NETWORK and c["asset"] == USDC, "asset")
    _address(c["payer"])
    _match(PIN, c["scope_sha256"], "scope")
    _need(c["scope_sha256"] != "0"*64, "scope")
    _integer(c["from_block"], 1)
    _need(c["from_block"] <= height, "horizon")
    _size(c["prior"], MAX_JOBS)
    _size(c["allocations"], MAX_EVENTS)
    offer = c["offer"]
    _keys(offer, "job amount")
    _match(ID, offer["job"], "job")
    _units(offer["amount"], 1)
    jobs = {}
    for r in c["prior"]:
        _keys(r, "job amount payee")
        k = r["job"]
        _match(ID, k, "job")
        _need(k != offer["job"] and k not in jobs, "job_reuse")
        if r["payee"] is not None:
            _address(r["payee"])
            _need(r["payee"] != c["payer"], "self")
        jobs[k] = _units(r["amount"], 1), r["payee"]
    return jobs


def _reader(view, c, height, block_hash):
    _keys(view, "reader network asset payer block hash finalized balance transfers")
    _match(ID, view["reader"], "reader")
    _integer(view["block"], 1)
    _need(all(view[k] == c[k] for k in ("network", "asset", "payer")), "scope_mismatch")
    _need(view["block"] == height and view["hash"] == block_hash and
          view["finalized"] is True, "checkpoint")
    balance = _units(view["balance"])
    _size(view["transfers"], MAX_EVENTS)
    seen, positions, blocks, transactions = {}, set(), {height: block_hash}, {}
    heights = {block_hash: height}
    for e in view["transfers"]:
        _keys(e, "tx log block hash asset sender recipient amount success removed")
        key = _identity(e)
        _integer(e["block"], 1)
        _hash(e["hash"])
        _address(e["recipient"])
        _need(c["from_block"] <= e["block"] <= height and
              blocks.setdefault(e["block"], e["hash"]) == e["hash"] and
              heights.setdefault(e["hash"], e["block"]) == e["block"] and
              transactions.setdefault(e["tx"], e["block"]) == e["block"], "history")
        _need(e["asset"] == USDC and e["sender"] == c["payer"] and
              e["recipient"] != c["payer"] and e["success"] is True and
              e["removed"] is False, "transfer")
        _units(e["amount"], 1)
        pos = e["block"], e["log"]
        _need(key not in seen and pos not in positions, "event_reuse")
        positions.add(pos)
        seen[key] = e
    return balance, seen


def _remaining(jobs, transfers, links):
    # A transaction can have many logs. A single log can cover many jobs.
    # Require both a unique position and one complete, approved partition.
    outstanding = {job: n for job, (n, _) in jobs.items()}
    used, count = set(), 0
    for link in links:
        _keys(link, "tx log parts")
        key = _identity(link)
        _need(key not in used and key in transfers, "allocation_link")
        used.add(key)
        event = transfers[key]
        _size(link["parts"], MAX_PARTS, 1)
        count += len(link["parts"])
        _need(count <= MAX_PARTS, "size")
        slots, recipients, allocated = set(), set(), 0
        for part in link["parts"]:
            _keys(part, "line job amount")
            line, job = part["line"], part["job"]
            _integer(line)
            _match(ID, job, "job")
            _need(line not in slots and job not in recipients, "part_reuse")
            slots.add(line)
            recipients.add(job)
            _need(job in jobs and jobs[job][1] == event["recipient"], "beneficiary")
            n = _units(part["amount"], 1)
            _need(n <= outstanding[job], "overallocated")
            outstanding[job] -= n
            allocated += n
        _need(allocated == int(event["amount"]), "partition")
    _need(set(transfers) == used, "unlinked")
    return outstanding


def _state(reason):
    return dict(version=VERSION, decision="hold", reason=reason, authorized_actions=[],
                requests_sent=0, funds_reserved=False, inputs_authenticated=False,
                settlement_established=False, liability_complete=False)


def check(raw, *, expected_case, height, block_hash, readers):
    """Return conditional arithmetic only. A failure never returns usable credit.

    The caller supplies a trusted SHA-256 case commitment, the finalized block
    number and hash, and two distinct reader labels. Labels cannot authenticate
    observations or prove independence. No clock or latest block is assumed.
    """
    try:
        _need(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES, "size")
        _match(PIN, expected_case, "pin")
        _integer(height, 1)
        _hash(block_hash)
        _need(type(readers) in (tuple, list) and len(readers) == 2, "reader")
        for label in readers:
            _match(ID, label, "reader")
        _need(readers[0] != readers[1], "reader")
        doc = json.loads(raw.decode("ascii"), object_pairs_hook=_pairs, parse_int=_natural,
                         parse_float=_reject, parse_constant=_reject)
        _keys(doc, "version case observations")
        _need(doc["version"] == VERSION, "version")
        c = doc["case"]
        _need(commitment(c) == expected_case, "case_mismatch")
        jobs = _case(c, height)
        views = doc["observations"]
        _size(views, 2, 2)
        a, b = [_reader(v, c, height, block_hash) for v in views]
        _need({v["reader"] for v in views} == set(readers), "reader")
        _need(a == b, "disagreement")
        balance, transfers = a
        remaining = _remaining(jobs, transfers, c["allocations"])
        before = sum(n for n, _ in jobs.values())
        due = sum(remaining.values())
        proposed = int(c["offer"]["amount"])
        alone = max(0, proposed - balance)
        together = max(0, proposed + due - balance)
        reason = "short_alone" if alone else "shared_shortfall" if together else "fits_listed"
        # At a fixed post-transfer balance, how much earlier liability would
        # evidence have to remove to change a shortfall into a fit? This is a
        # bound on investigation, never an instruction to discard an award.
        threshold = count = None
        if reason == "shared_shortfall":
            threshold = str(together)
            possible = 0
            for count, n in enumerate(sorted(remaining.values(), reverse=True), 1):
                possible += n
                if possible >= together:
                    break
        # Balance is after the included transfers. Subtract only what remains.
        return dict(_state(reason), block=height, block_hash=block_hash, case_sha256=expected_case,
                    input_sha256=_digest(doc), units="atomic Base USDC", balance=str(balance),
                    proposed=str(proposed), earlier=str(before), allocated=str(before - due),
                    outstanding=str(due), remaining={k: str(v) for k, v in sorted(remaining.items())},
                    prior_reduction_to_fit=threshold, min_jobs_to_explain=count,
                    gap_alone=str(alone), gap_together=str(together), events=len(transfers))
    except _Issue as e:
        return _state(str(e))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return _state("invalid")
