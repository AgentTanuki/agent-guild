"""Fictional event IDs and asset, offline. Run from this checkout with Python 3.10+."""
from dataclasses import asdict
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_escrow_return import (  # noqa: E402
    EXPIRED, REFUNDED, TRANSFER, Observation, Order, assess,
)
from agentguild_work_proposal import Need, review  # noqa: E402


def address(n):
    return "0x" + f"{n:040x}"


def word(n):
    return "0x" + f"{n:064x}"


def job(status, memo=b"example"):
    words = [32, 7, 1, 2, 3, 288, 4100, 2000, status, 0, len(memo)]
    tail = memo + bytes(-len(memo) % 32)
    return "0x" + (b"".join(n.to_bytes(32, "big") for n in words) + tail).hex()


ORDER = Order(escrow=address(8), token=address(9), client=address(1),
              job_id=7, amount=4100, deadline=2000, funded_height=100, funded=job(1))
REFUND = Need(ORDER.escrow, "evm_contract", "refund_receipt", "example.returns", 30000)
SAFETY = Need(ORDER.escrow, "evm_contract", "contract_safety", "contract.guard", 30000)


def proposal():
    return dict(
        schemaVersion="1.0.0", resolutionState="GENERATABLE", unresolvedRequirements=[],
        canonicalObjective=dict(id="same-label", summary="Check the refund",
            subject=dict(kind="evm_contract", network="eip155:8453", id=ORDER.escrow),
            requestedEvidenceTypes=["contract_safety"]),
        supportedCapabilities=["contract.guard"],
        pricing=dict(currency="USDC", withinMaxBudget=True, selectedTotalPriceUsd=0.03, kind="estimate"),
    )


def snapshot(code=5, timestamp=2250, proof=True):
    block = dict(number="0x70", hash=word(40), timestamp=hex(timestamp))
    receipt = None
    if proof:
        link = dict(blockNumber=block["number"], blockHash=block["hash"],
                    transactionHash=word(88), transactionIndex="0x2")
        # A caller who is not the client can initiate a return to the client.
        rows = [
            (8, [EXPIRED, word(7)], "0x"),
            (8, [REFUNDED, word(7), word(1)], word(4100)),
            (9, [TRANSFER, word(8), word(1)], word(4100)),
        ]
        logs = [dict(**link, address=address(issuer), topics=topics, data=data,
                     removed=False, logIndex=hex(i), blockTimestamp=block["timestamp"])
                for i, (issuer, topics, data) in enumerate(rows, 5)]
        receipt = dict(link, status="0x1", to=address(8), logs=logs, **{"from": address(6)})
    return Observation(8453, ORDER.escrow, ORDER.token, block, job(code), receipt)


def run():
    raw = json.dumps(proposal()).encode()
    return dict(
        synthetic=True,
        proposal_for_safety=review(SAFETY, raw).next_step,
        proposal_for_refund=review(REFUND, raw).reasons,
        observations=[asdict(assess(ORDER, snapshot(*s), snapshot(*s), at_height=112))
                      for s in ((1, 1999, False), (1, 2000, False), (5, 2250, False), (5, 2250, True))],
    )


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
