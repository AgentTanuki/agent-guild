"""Offline ARLJobs v5 deadline and return check. Python 3.10+, standard library.

Use two independently authenticated finalized Base views of the same height.
Pin the deployment, token and funded order before a worker handoff.
No RPC, URL loading, order closure, claim, retry or payment.
"""
from dataclasses import dataclass, field
from hashlib import sha256
import re


class Hold(ValueError):
    """Evidence is incomplete, conflicting, or outside this narrow profile."""


EXPIRED = "0x97237956f8810192811e2c3f273fd02c5d6295206fdd9c62e6fe2bfc19ba9232"
REFUNDED = "0x7ca5472b7ea78c2c0141c5a12ee6d170cf4ce8ed06be3d22c8252ddfc7a6a2c4"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
STATES = ("open", "funded", "submitted", "completed", "rejected", "expired")


@dataclass(frozen=True)
class Order:
    # Locally authenticated terms including the exact getJob result while funded.
    escrow: str
    token: str
    client: str
    job_id: int
    amount: int
    deadline: int
    funded_height: int
    funded: str


@dataclass(frozen=True)
class Observation:
    # All observations must be from the indicated escrow, asset and block.
    chain_id: int
    escrow: str
    payment_token: str
    block: dict
    job: str
    receipt: dict | None = None


@dataclass(frozen=True)
class Result:
    height: int
    block_hash: str
    elapsed_seconds: int
    status: str
    finding: str
    event: tuple[str, int] | None = None
    authorizes_payment: bool = field(default=False, init=False)
    authorizes_claim: bool = field(default=False, init=False)


def _check(ok):
    if not ok:
        raise Hold("unconfirmed escrow record")


def _hex(text, length):
    _check(type(text) is str and len(text) == 2 + length and
           re.fullmatch(r"0x[0-9a-fA-F]+", text) and int(text, 16) != 0)
    return text.lower()


def _positive(n):
    _check(type(n) is int and 0 < n < 2**256)
    return n


def _number(s):
    _check(type(s) is str and re.fullmatch(r"0x(?:0|[1-9a-f][0-9a-f]{0,63})", s))
    return int(s, 16)


def _word(n):
    return f"0x{n:064x}"


def _state(data, order):
    # ABI return of getJob(uint256), a single dynamic tuple. Only the status
    # word may change after funding. The description remains opaque bytes.
    _check(type(data) is str and 706 <= len(data) <= 2754 and
           re.fullmatch(r"0x[0-9a-fA-F]+", data) and (len(data) - 2) % 64 == 0)
    blob = bytes.fromhex(data[2:])
    head = [int.from_bytes(blob[i:i + 32], "big") for i in range(0, 352, 32)]
    offset, job, buyer, provider, evaluator, desc, amount, deadline, code, hook, size = head
    _check((offset, desc, hook) == (32, 288, 0))
    _check(0 < provider < 2**160 and 0 < evaluator < 2**160 and 0 <= code < len(STATES))
    _check(size <= 1024 and len(blob) == 352 + 32 * ((size + 31) // 32))
    _check(not any(blob[352 + size:]))
    _check(job == _positive(order.job_id) and amount == _positive(order.amount))
    _check(deadline == _positive(order.deadline) and buyer == int(_hex(order.client, 40), 16))
    return STATES[code], sha256(blob[:256] + blob[288:]).digest()


def _return_event(order, receipt, header, escrow, client, token):
    _check(type(receipt) is dict and receipt["status"] == "0x1")
    _check(_hex(receipt["to"], 40) == escrow)
    # The original client is the beneficiary. The outer caller may differ.
    _hex(receipt["from"], 40)
    tx = _hex(receipt["transactionHash"], 64)
    tx_index = _number(receipt["transactionIndex"])
    height = _number(header["number"])
    block_hash = _hex(header["hash"], 64)
    _check(_number(receipt["blockNumber"]) == height and _hex(receipt["blockHash"], 64) == block_hash)
    logs = receipt["logs"]
    _check(type(logs) is list and len(logs) == 3)
    job, value = _word(order.job_id), _word(order.amount)
    payer, beneficiary = _word(int(escrow, 16)), _word(int(client, 16))
    expect = (
        (escrow, [EXPIRED, job], "0x"),
        (escrow, [REFUNDED, job, beneficiary], value),
        (token, [TRANSFER, payer, beneficiary], value),
    )
    last = None
    for log, (emitter, topics, data) in zip(logs, expect):
        _check(type(log) is dict and log["removed"] is False)
        _check(_hex(log["transactionHash"], 64) == tx and _number(log["transactionIndex"]) == tx_index)
        _check(_number(log["blockNumber"]) == height and _hex(log["blockHash"], 64) == block_hash)
        if "blockTimestamp" in log:
            _check(_number(log["blockTimestamp"]) == _number(header["timestamp"]))
        _check(_hex(log["address"], 40) == emitter)
        _check(type(log["topics"]) is list and log["topics"] == topics and log["data"] == data)
        index = _number(log["logIndex"])
        _check(last is None or index == last + 1)
        last = index
    return tx, last


def _inspect(order, view):
    _check(type(order) is Order and type(view) is Observation)
    _check(type(view.chain_id) is int and view.chain_id == 8453)
    escrow, token, client = (_hex(x, 40) for x in (order.escrow, order.token, order.client))
    _check(len({escrow, token, client}) == 3)
    _check(_hex(view.escrow, 40) == escrow and _hex(view.payment_token, 40) == token)
    start, pinned = _state(order.funded, order)
    status, current = _state(view.job, order)
    _check(start == "funded" and pinned == current and status != "open")
    head = view.block
    _check(type(head) is dict)
    number = _positive(_number(head["number"]))
    _check(number >= _positive(order.funded_height))
    _check(number != order.funded_height or status == "funded")
    block_hash = _hex(head["hash"], 64)
    delay = _positive(_number(head["timestamp"])) - order.deadline
    event = None
    if view.receipt is not None:
        _check(status == "expired" and delay >= 0)
        event = _return_event(order, view.receipt, head, escrow, client, token)
        outcome = "direct_return_observed"
    elif status == "expired":
        _check(delay >= 0)
        outcome = "return_receipt_needed"
    elif status in ("funded", "submitted"):
        outcome = "deadline_passed_no_return_proof" if delay >= 0 else "before_deadline"
    else:
        outcome = "different_terminal_path"
    return Result(number, block_hash, delay, status, outcome, event)


def assess(order, first, second, *, at_height):
    """Require two consistent observations. Caller verifies finality and origin.

    A receipt belongs at its own block. Later observations without the logs
    cannot establish a return. Persist an accepted event separately and apply
    its (Base transaction, log index) at most once across your entire journal.
    """
    try:
        a, b = _inspect(order, first), _inspect(order, second)
        _check(a == b and a.height == _positive(at_height))
        if a.event:
            for key in ("from", "transactionIndex"):
                _check(first.receipt[key].lower() == second.receipt[key].lower())
        return a
    except (KeyError, TypeError, AttributeError, IndexError):
        raise Hold("missing escrow evidence") from None
