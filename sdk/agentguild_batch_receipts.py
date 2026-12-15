"""Local evidence for a worker paid in a batch of Base USDC transfers.

The caller verifies the chain observations and pins the operator's Ed25519
public key separately. No chain client, private keys, posting or payment.
Amounts are integers in millionths. See verifiers/payout-positions/README.md.
"""

import hashlib
import json
from decimal import Decimal
from math import factorial
import re


CHAIN = "eip155:8453"
TOKEN = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
DOMAIN = "agent-guild/base-usdc-item-receipt/v1"
_MAX = 2**256 - 1
_LIMIT = 512
_DENY = dict(authorizes_payment=False, authorizes_retry=False, authorizes_refund=False)


class Hold(ValueError):
    """The inputs cannot support a local comparison."""


def _need(ok, issue):
    if not ok:
        raise Hold(issue)


def _shape(x, fields):
    _need(type(x) is dict and x.keys() == set(fields.split()) and
          all(type(k) is str for k in x), "shape")


def _hex(x, size, prefix=""):
    _need(type(x) is str and len(x) == size+len(prefix) and x.startswith(prefix) and
          re.fullmatch("[0-9a-f]+", x[len(prefix):]) and int(x[len(prefix):], 16) != 0, "identifier")
    return x


def _addr(x):
    return _hex(x, 40, "0x")


def _amount(x):
    _need(type(x) is int and 1 <= x <= _MAX, "amount")
    return x


def _position(tx, index):
    _need(type(index) is int and 0 <= index < 2**53, "block_log_index")
    return _hex(tx, 64, "0x"), index


def _list(x, minimum=0):
    _need(type(x) is list and minimum <= len(x) <= _LIMIT, "list_size")
    return x


def _inputs(snapshot):
    _shape(snapshot, "run chain token sender items events")
    _need(snapshot["chain"] == CHAIN and snapshot["token"] == TOKEN, "asset")
    _hex(snapshot["run"], 64)
    sender = _addr(snapshot["sender"])
    items, events, blocks, occupied = {}, {}, {}, set()
    for x in _list(snapshot["items"], 1):
        _shape(x, "ticket atomic recipient")
        ticket = _hex(x["ticket"], 64)
        _need(ticket not in items, "duplicate_ticket")
        _amount(x["atomic"])
        if x["recipient"] is not None:
            _need(_addr(x["recipient"]) != sender, "recipient")
        items[ticket] = x
    for x in _list(snapshot["events"]):
        _shape(x, "tx block index sender recipient atomic chain token confirmed")
        _need(x["chain"] == CHAIN and x["token"] == TOKEN and x["sender"] == sender
              and x["confirmed"] is True, "unverified_event")
        _need(_addr(x["recipient"]) != sender, "recipient")
        _amount(x["atomic"])
        key = _position(x["tx"], x["index"])
        block = _hex(x["block"], 64, "0x")
        _need(blocks.setdefault(x["tx"], block) == block, "conflicting_blocks")
        _need(key not in events and (block, x["index"]) not in occupied, "event_collision")
        occupied.add((block, x["index"]))
        events[key] = x
    return items, events


def _message(snapshot, event, items, tickets):
    rows = []
    for t in _list(tickets, 1):
        _need(_hex(t, 64) in items, "unknown_ticket")
        item = items[t]
        _need(item["recipient"] == event["recipient"], "missing_or_changed_destination")
        rows.append([t, str(item["atomic"])])
    _need(len(set(tickets)) == len(tickets), "duplicate_allocation")
    _need(sum(items[t]["atomic"] for t in tickets) == event["atomic"], "unbalanced_event")
    # Arrays only, ASCII hex strings and canonical decimal strings. No JSON numbers.
    doc = [DOMAIN, snapshot["run"], CHAIN, TOKEN, snapshot["sender"],
           event["block"], event["tx"], str(event["index"]), event["recipient"],
           str(event["atomic"]), sorted(rows)]
    return json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("ascii")


def statement_bytes(snapshot, tx, index, tickets):
    """Canonical bytes for the payer. Signing remains outside this module."""
    items, events = _inputs(snapshot)
    key = _position(tx, index)
    _need(key in events, "unknown_event")
    return _message(snapshot, events[key], items, tickets)


def _verify(authority, message, signature):
    _need(type(authority) is bytes and len(authority) == 32 and
          authority not in (bytes(32), b"\x01"+bytes(31)), "pinned_key_required")
    _need(type(signature) is str and len(signature) == 128 and
          re.fullmatch("[0-9a-f]{128}", signature), "signature")
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        raise Hold("verifier_unavailable") from None
    try:
        Ed25519PublicKey.from_public_bytes(authority).verify(bytes.fromhex(signature), message)
    except (InvalidSignature, ValueError):
        raise Hold("signature") from None


def _ways(items, events):
    """Number of hypothetical whole-item allocations. Never evidence of payment."""
    if not items:
        return "1" if not events else "0"
    units = {x["atomic"] for x in items}
    if len(units) != 1:
        return None
    unit, = units
    slots = {}
    divisor = 1
    if sum(e["atomic"] for e in events) != len(items)*unit:
        return "0"
    for e in events:
        count, remainder = divmod(e["atomic"], unit)
        if remainder:
            return "0"
        slots[e["recipient"]] = slots.get(e["recipient"], 0) + count
        divisor *= factorial(count)
    # Count assignments to labelled slots, respecting known destinations. Then
    # divide out permutations inside each event, whose slots are interchangeable.
    assignments, free = 1, 0
    for item in items:
        address = item["recipient"]
        if address is None:
            free += 1
        else:
            n = slots.get(address, 0)
            if not n:
                return "0"
            assignments *= n
            slots[address] -= 1
    count = assignments * factorial(free) // divisor
    # Avoid large-int JSON limits even in processes with a low digit threshold.
    return str(Decimal(count))


def _compare(snapshot, statements, authority):
    items, events = _inputs(snapshot)
    allocated, signed = set(), set()
    checked = []
    total_lines = 0
    for statement in _list(statements):
        _shape(statement, "tx index tickets signature")
        key = _position(statement["tx"], statement["index"])
        _need(key in events and key not in signed, "unknown_or_repeated_event")
        event = events[key]
        tickets = _list(statement["tickets"], 1)
        total_lines += len(tickets)
        _need(total_lines <= len(items), "too_many_allocations")
        message = _message(snapshot, event, items, tickets)
        _need(allocated.isdisjoint(tickets), "ticket_reuse")
        _verify(authority, message, statement["signature"])
        digest = hashlib.sha256(message).hexdigest()
        allocated.update(tickets)
        signed.add(key)
        checked.append(dict(statement_sha256=digest, tx=key[0], index=key[1], tickets=sorted(tickets)))
    remaining = [x for t, x in items.items() if t not in allocated]
    unused = [x for k, x in events.items() if k not in signed]
    ways = _ways(remaining, unused)
    if not remaining and not unused:
        state = "all_linked"
    elif signed:
        state = "partial"
    else:
        state = "unlinked"
    return dict(state=state, linked=sorted(checked, key=lambda x: x["statement_sha256"]),
                tickets_open=sorted(set(items)-allocated),
                events_open=[dict(tx=t, index=i) for t, i in sorted(set(events)-signed)],
                open_item_atomic=str(sum(x["atomic"] for x in remaining)),
                open_event_atomic=str(sum(x["atomic"] for x in unused)),
                hypothetical_remaining_assignments=ways, **_DENY)


def compare(snapshot, statements=None, *, authority=None):
    """Verify whole-event item lists against one independently frozen local snapshot.

    A link needs a signature, an exact event and pre-bound destinations. A
    possible or even unique assignment based on values leaves the items open.
    The local inputs must contain no duplicate JSON fields. Neither matching
    the signature nor counting possibilities grants any spending authority.
    """
    try:
        return _compare(snapshot, [] if statements is None else statements, authority)
    except Hold as exc:
        return dict(state="hold", reason=str(exc), **_DENY)
