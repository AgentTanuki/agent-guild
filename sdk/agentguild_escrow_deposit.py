"""Compare a job listing with two independently obtained Base escrow observations.

Offline only. The caller supplies the authentic agreement, a trusted finalized
height and two independent, authenticated readbacks. A match cannot prove job
authority, exclusive use, assignment to a particular worker or a worker payout.
See verifiers/escrow-deposit for the supported contract shape and exclusions.
"""
from dataclasses import dataclass
import re
from typing import Optional

from eth_hash.auto import keccak


CHAIN = 8453
TOKEN = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
TRANSFER = "0x" + keccak(b"Transfer(address,address,uint256)").hex()
DEPOSIT = "0x" + keccak(b"Deposited(bytes32,address,uint256,uint256)").hex()
VIEW = "0x" + keccak(b"escrows(bytes32)").hex()[:8]
_ZERO = "0x" + "00" * 20
_U256 = 2**256 - 1


class Hold(ValueError):
    """No determination can be made. Never retry a payment on this basis."""


@dataclass(frozen=True)
class Terms:
    job_id: str
    escrow: str
    gross_atomic: int
    height: int
    block_hash: str
    expected_poster: Optional[str] = None
    expected_fee_atomic: Optional[int] = None


@dataclass(frozen=True)
class Listing:
    funded: bool
    transaction: Optional[str]


@dataclass(frozen=True)
class Read:
    chain_id: int
    head: dict
    query: list
    result: str
    receipt: Optional[dict] = None
    deposit_block: Optional[dict] = None


def _need(ok, why):
    if not ok:
        raise Hold(why)


def _uint(n, minimum=0, maximum=_U256):
    return type(n) is int and minimum <= n <= maximum


def _hex(s, size):
    return (type(s) is str and len(s) == size + 2 and re.fullmatch("0x[0-9a-f]+", s)
            and int(s, 16) > 0)


def _quantity(s):
    _need(type(s) is str and len(s) <= 18 and re.fullmatch("0x(?:0|[1-9a-f][0-9a-f]*)", s),
          "invalid_quantity")
    return int(s, 16)


def _address_topic(s):
    return "0x" + "0" * 24 + s[2:]


def job_key(job_id):
    """Keccak-256 of 32 lowercase, undashed ASCII hex characters."""
    _need(type(job_id) is str and len(job_id) == 36 and
          re.fullmatch("[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", job_id)
          and int(job_id.replace("-", ""), 16) > 0, "invalid_job")
    return "0x" + keccak(job_id.replace("-", "").encode("ascii")).hex()


def lookup(terms):
    """eth_call parameters only. No endpoint is chosen or contacted."""
    _need(type(terms) is Terms and _hex(terms.escrow, 40) and terms.escrow != TOKEN
          and _uint(terms.gross_atomic, 1) and _uint(terms.height, 1, 2**64-1)
          and _hex(terms.block_hash, 64), "invalid_terms")
    if terms.expected_poster is not None:
        _need(_hex(terms.expected_poster, 40) and terms.expected_poster != terms.escrow,
              "invalid_poster")
    if terms.expected_fee_atomic is not None:
        _need(_uint(terms.expected_fee_atomic, 0, terms.gross_atomic-1), "invalid_fee")
    return [{"to": terms.escrow, "data": VIEW + job_key(terms.job_id)[2:]}, hex(terms.height)]


def _decode(raw, latest):
    _need(type(raw) is str and len(raw) == 642 and re.fullmatch("0x[0-9a-f]{640}", raw),
          "invalid_view")
    words = [int(raw[n:n+64], 16) for n in range(2, 642, 64)]
    if not any(words):
        return None
    poster, worker, net, fee, stamp, assigned, released, refunded, disputed, resolved = words
    _need(0 < poster < 2**160 and worker < 2**160 and net > 0 and net + fee <= _U256
          and 0 < stamp <= latest and all(flag in (0, 1) for flag in words[5:]),
          "malformed_state")
    _need(bool(worker) == bool(assigned) and not (released and refunded)
          and not (released and not assigned), "inconsistent_state")
    return (f"0x{poster:040x}", f"0x{worker:040x}", net, fee, stamp,
            bool(released), bool(refunded), bool(disputed), bool(resolved))


def _proof(t, state, receipt, header):
    _need(type(receipt) is dict and type(header) is dict, "receipt_and_header_required")
    poster, _, net, fee, timestamp, *_ = state
    tx = receipt["transactionHash"]
    height = _quantity(header["number"])
    index = _quantity(receipt["transactionIndex"])
    _need(_hex(tx, 64) and receipt["status"] == "0x1" and receipt["from"] == poster
          and receipt["to"] == t.escrow and poster != t.escrow, "direct_deposit_required")
    _need(0 < height <= t.height and _hex(header["hash"], 64)
          and (height < t.height or header["hash"] == t.block_hash)
          and receipt["blockNumber"] == header["number"] and receipt["blockHash"] == header["hash"]
          and _quantity(header["timestamp"]) == timestamp, "deposit_block_conflict")
    logs = receipt["logs"]
    _need(type(logs) is list and len(logs) == 2, "unexpected_log_count")
    for log in logs:
        _need(type(log) is dict and log["removed"] is False and type(log["topics"]) is list
              and all(log[k] == receipt[k] for k in
                      ("transactionHash", "transactionIndex", "blockHash", "blockNumber"))
              and log.get("blockTimestamp", header["timestamp"]) == header["timestamp"],
              "log_location_conflict")
    move, deposit = logs
    pos = _quantity(move["logIndex"])
    _need(_quantity(deposit["logIndex"]) == pos + 1, "log_order_conflict")
    _need(move["address"] == TOKEN and
          move["topics"] == [TRANSFER, _address_topic(poster), _address_topic(t.escrow)]
          and move["data"] == f"0x{net + fee:064x}", "asset_transfer_conflict")
    _need(deposit["address"] == t.escrow and
          deposit["topics"] == [DEPOSIT, job_key(t.job_id), _address_topic(poster)]
          and deposit["data"] == f"0x{net:064x}{fee:064x}", "job_event_conflict")
    return tx, height, header["hash"], index, pos + 1


def _one(t, r):
    _need(type(r) is Read and type(r.chain_id) is int and r.chain_id == CHAIN
          and type(r.head) is dict and type(r.query) is list and r.query == lookup(t),
          "wrong_query")
    _need(_quantity(r.head["number"]) == t.height and r.head["hash"] == t.block_hash,
          "wrong_cutoff")
    now = _quantity(r.head["timestamp"])
    _need(now > 0, "invalid_time")
    state = _decode(r.result, now)
    proof = None
    if r.receipt is not None or r.deposit_block is not None:
        _need(state is not None, "empty_state_with_receipt")
        proof = _proof(t, state, r.receipt, r.deposit_block)
        if proof[1] == t.height:
            _need(state[4] == now, "cutoff_time_conflict")
    return now, state, proof


def _result(status, **fields):
    return dict(schema="agent-guild/escrow-deposit/v1", status=status, **fields,
                observation_only=True, authorizes_work=False, authorizes_claim=False,
                authorizes_payment=False, authorizes_replay=False, authorizes_refund=False,
                worker_payment_proven=False, job_authority_proven=False)


def assess(terms, listing, first, second):
    """Compare two reads at the caller's pinned cutoff. All outcomes withhold authority.

    The current listing is an observation. Only pass known terms in the first
    argument. Do not obtain the contract address or expected payer from a bidder.
    """
    try:
        lookup(terms)
        _need(type(listing) is Listing and type(listing.funded) is bool and
              (listing.transaction is None or _hex(listing.transaction, 64)), "invalid_listing")
        _need(first is not second, "separate_reads_required")
        a, b = _one(terms, first), _one(terms, second)
        _need(a == b, "reader_disagreement")
        _, state, proof = a
        if state is None:
            label = "listing_only" if listing.funded or listing.transaction else "empty_at_cutoff"
            return _result(label, deposit_confirmed=False)
        if proof is None:
            return _result("receipt_needed", deposit_confirmed=False)
        poster, worker, net, fee, _, released, refunded, disputed, resolved = state
        mismatches = []
        if terms.expected_poster is not None and terms.expected_poster != poster:
            mismatches.append("poster")
        if terms.gross_atomic != net + fee:
            mismatches.append("gross_atomic")
        if terms.expected_fee_atomic is not None and terms.expected_fee_atomic != fee:
            mismatches.append("fee_atomic")
        if listing.transaction and proof[0] != listing.transaction:
            mismatches.append("transaction")
        if mismatches:
            label = "terms_conflict"
        elif not listing.funded:
            label = "deposit_despite_unfunded_listing"
        elif listing.transaction is None:
            label = "listing_reference_missing"
        else:
            label = "listing_and_deposit_agree"
        return _result(label, deposit_confirmed=True, differences=mismatches,
                       poster_checked=terms.expected_poster is not None,
                       fee_checked=terms.expected_fee_atomic is not None,
                       assigned=worker != _ZERO, released=released, refunded=refunded,
                       disputed=disputed, dispute_resolved=resolved,
                       deposit_log_index=proof[-1], gross_atomic=str(net + fee),
                       net_atomic=str(net), fee_atomic=str(fee))
    except Hold as problem:
        return _result("indeterminate", reason=str(problem))
    except (KeyError, TypeError, ValueError, IndexError, OverflowError):
        return _result("indeterminate", reason="malformed_evidence")
