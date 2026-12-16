"""Read-only comparison for Quillet 0.1.0 and independently verified Base USDC events.

Offline. No database, HTTP, wallet or posting API. Supply one consistent ledger
snapshot and a complete retained set of prior uses. The caller must authenticate
the original invoice links and the transfer observations independently.
Never infer a link from price, timing or a missing response.
"""
from collections import Counter
from hashlib import sha256
import json
import re


MAXIMUM = 2**53 - 1
SCHEMA = "agent-guild/invoice-recovery/v1"
ASSET = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
FIELDS = {"chain", "token", "sender", "recipient", "amount_atomic"}
EVENT = {"tx", "log_index"}


def _need(condition):
    if not condition:
        raise ValueError("unsupported or inconsistent inputs")


def _positive(x):
    _need(type(x) is int and 0 < x <= MAXIMUM)
    return x


def _text(x, pattern):
    _need(type(x) is str and re.fullmatch(pattern, x))
    return x


def _hash(s, length):
    value = _text(s, "0x[0-9a-fA-F]{%d}" % length)
    _need(int(value, 16) != 0)
    return value.lower()


def _units(s):
    _text(s, r"(?:0|[1-9][0-9]{0,9})\.[0-9]{6}")
    amount = int(s.replace(".", ""))
    _need(amount <= MAXIMUM)
    return amount


def _number(s):
    _text(s, r"INV-[0-9]{4,16}")
    _need(s == f"INV-{_positive(int(s[4:])):04d}")
    return s


def _rows(xs, limit):
    _need(type(xs) is list and len(xs) <= limit)
    for item in xs:
        _need(type(item) is dict)
    return xs


def _ref(row):
    ix = row["log_index"]
    _need(type(ix) is int and 0 <= ix <= MAXIMUM)
    return _hash(row["tx"], 64), ix


def _terms(row):
    _need(row["chain"] == "eip155:8453" and row["token"] == ASSET)
    a, b = _hash(row["sender"], 40), _hash(row["recipient"], 40)
    _need(a != b)
    raw = _text(row["amount_atomic"], r"[1-9][0-9]{0,15}")
    return a, b, _positive(int(raw))


def event_digest(row):
    """Local event locator. No proof of authority or anonymity."""
    _terms(row)
    tx, index = _ref(row)
    label = f"eip155:8453/erc20:{ASSET}/{tx}#{index}"
    return sha256(label.encode("ascii")).hexdigest()


def _job(row, terms):
    if "job_key" in row:
        return terms[0], _hash(row["job_key"], 64)
    return None


def _unavailable():
    return dict(schema=SCHEMA, status="hold_batch", results=[], recovered={},
                authorizes_booking=False, authorizes_payment=False,
                authorizes_replay=False, authorizes_delivery=False)


def _index(records):
    facts, by_job = {}, {}
    for r in _rows(records, 512):
        _need(set(r) in (FIELDS | EVENT, FIELDS | EVENT | {"job_key"}))
        key = _ref(r)
        _need(key not in facts)
        terms = _terms(r)
        job = _job(r, terms)
        if job is not None:
            _need(job not in by_job)
            by_job[job] = key
        facts[key] = terms, job, event_digest(r)
    return facts, by_job


def _history(payments):
    # Include unattached rows. An old reference that names only a transaction
    # blocks every event in that transaction. A method alias cannot reset usage.
    identifiers, whole, single, invoice_numbers = {}, set(), set(), set()
    for p in _rows(payments, 4096):
        ident = _positive(p["id"])
        _need(ident not in identifiers)
        identifiers[ident] = p
        if p["invoice"] is not None:
            invoice_numbers.add(_number(p["invoice"]))
        _text(p["currency"], r"[A-Z0-9]{2,10}")
        # A bare transaction typed under a different currency or method is
        # still a possible use. Don't let it become evidence of a fresh event.
        ref = p["reference"]
        if p["currency"] != "USDC" and not (type(ref) is str and ref.lower().startswith("0x")):
            continue
        if p["currency"] == "USDC":
            _need(_units(p["amount"]) > 0)
        _text(ref, r"0x[0-9a-fA-F]{64}(?:#(?:0|[1-9][0-9]{0,15}))?")
        tx, separator, log = ref.partition("#")
        tx = _hash(tx, 64)
        if not separator:
            _need(tx not in whole and all(t != tx for t, _ in single))
            whole.add(tx)
        else:
            key = _ref({"tx": tx, "log_index": int(log)})
            _need(tx not in whole and key not in single)
            single.add(key)
    return whole, single, invoice_numbers, identifiers


def _links(links, by_job):
    by_number, identifiers, uses, jobs = {}, set(), Counter(), Counter()
    for row in _rows(links, 512):
        base = FIELDS | {"number", "invoice_id", "client_id"}
        _need(set(row) in (base | EVENT, base | {"job_key"}, base | EVENT | {"job_key"}))
        name = _number(row["number"])
        ident = _positive(row["invoice_id"])
        _need(ident not in identifiers and name not in by_number)
        identifiers.add(ident)
        terms = _terms(row)
        job = _job(row, terms)
        event = _ref(row) if "tx" in row else by_job.get(job)
        if event is not None:
            uses[event] += 1
        if job is not None:
            jobs[job] += 1
        by_number[name] = (ident, _positive(row["client_id"]), event, terms, job)
    return by_number, uses, jobs


def _compare(invoices, payments, links, first, second):
    _need(first is not second)
    facts, by_job = _index(first)
    _need((facts, by_job) == _index(second))
    whole, used, recorded, prior = _history(payments)
    bindings, counts, jobs = _links(links, by_job)
    rows = _rows(invoices, 512)
    _need(rows)
    numbers = {_number(row["number"]) for row in rows}
    _need(len(numbers) == len({_positive(r["id"]) for r in rows}) == len(rows))
    _need(set(bindings) <= numbers)
    result = _unavailable()
    result["status"] = "comparison_only"
    attached = set()
    for row in rows:
        num = row["number"]
        client = _positive(row["client"]["id"])
        flag = row["status"]
        _need(flag in ("draft", "sent", "paid", "void"))
        paid = 0
        for p in _rows(row["payments"], 4096):
            _need(p["invoice"] == num and _positive(p["client_id"]) == client
                  and p["currency"] == row["currency"] and p["id"] not in attached
                  and prior[_positive(p["id"])] == p)
            attached.add(p["id"])
            if row["currency"] == "USDC":
                paid += _units(p["amount"])
        if row["currency"] == "USDC":
            _need(_units(row["paid"]) == paid)
        if flag != "sent" or row["currency"] != "USDC":
            issue = "out_of_scope"
        elif paid or num in recorded:
            issue = "prior_payment"
        elif not _units(row["amount_due"]) or _units(row["amount_due"]) != _units(row["total"]):
            issue = "balance_conflict"
        elif num not in bindings:
            issue = "missing_link"
        else:
            ident, counterparty, key, expected, job = bindings[num]
            if (ident, counterparty, expected[-1]) != (row["id"], client, _units(row["amount_due"])):
                issue = "invoice_conflict"
            elif job is not None and jobs[job] != 1:
                issue = "shared_job"
            elif key is None:
                issue = "event_unobserved"
            elif counts[key] != 1:
                issue = "shared_event"
            elif key[0] in whole or key in used:
                issue = "reference_used"
            elif key not in facts:
                issue = "event_unobserved"
            elif facts[key][0] != expected:
                issue = "transfer_conflict"
            elif job is None and facts[key][1] is not None:
                issue = "missing_job"
            elif facts[key][1] != job:
                issue = "job_conflict"
            else:
                issue = "linked_candidate"
                if job is not None:
                    result["recovered"][num] = facts[key][2]
        result["results"].append(dict(number=num, status=issue))
    _need(attached == {i for i, p in prior.items() if p["invoice"] in numbers})
    return result


def compare(invoices, payments, *, authenticated_links, first, second):
    """Find candidates for review. Inspect each status. Never post or send funds.

    Links come from retained, independently authenticated obligations. The
    two event sets must come from separately verified finalized Base receipts.
    This helper cannot authenticate those sources, check archive completeness,
    reserve an event, or notice another worker updating a different snapshot.
    """
    try:
        return _compare(invoices, payments, authenticated_links, first, second)
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return _unavailable()


def _unique(pairs):
    obj = dict(pairs)
    _need(len(obj) == len(pairs))
    return obj


def _reject_constant(_):
    raise ValueError("invalid number")


def read_packet(payload):
    """Read a bounded JSON packet without exposing invalid inputs in diagnostics."""
    try:
        _need(type(payload) is bytes and len(payload) <= 2_097_152)
        packet = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique,
                            parse_constant=_reject_constant)
        _need(type(packet) is dict and set(packet) == {
            "invoices", "payments", "authenticated_links", "first", "second"})
        return compare(**packet)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return _unavailable()


if __name__ == "__main__":
    import sys
    response = read_packet(sys.stdin.buffer.read(2_097_153))
    print(json.dumps(response, separators=(",", ":")))
    raise SystemExit(2 if response["status"] == "hold_batch" else 0)
