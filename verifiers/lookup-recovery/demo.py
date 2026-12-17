"""Fictional checkout. No connections, payments or signing."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_lookup_review import CHAIN, TOKEN, TRANSFER, compare_report, recovery_request

TARGET, BLOCK, FEE = ("0x" + c * 64 for c in "abc")
PAYOR, ROUTER = ("0x" + c * 40 for c in "12")


def encoded(x):
    return json.dumps(x, separators=(",", ":")).encode("ascii")


def example():
    def word(x):
        return "0x" + x[2:].rjust(64, "0")

    def amount(x):
        return f"{x//1000000}.{x%1000000:06}".rstrip("0").rstrip(".")

    receipt = dict(transactionHash=TARGET, blockHash=BLOCK, blockNumber="0x12",
                   transactionIndex="0xf", status="0x1", logs=[], to=ROUTER)
    receipt["from"] = PAYOR
    report = dict(service="base-onchain", kind="transaction", chain_id=CHAIN, chain="base",
                  tx_hash=TARGET, block_number=18, status="success", to=ROUTER, found=True,
                  logs_truncated=False, logs_count=3, logs=[], not_checked=["order allocation"])
    report["from"] = PAYOR
    amounts = (400_000, 400_000, 20_500)
    for i, n in enumerate(amounts):
        index = 51+i
        recipient = "0x"+str(i+3)*40
        topics = [TRANSFER, word(PAYOR), word(recipient)]
        data = "0x"+format(n, "064x")
        receipt["logs"].append(dict(address=TOKEN, topics=topics[:], data=data, logIndex=hex(index),
                                    blockNumber="0x12", blockHash=BLOCK, transactionHash=TARGET,
                                    transactionIndex="0xf", removed=False))
        row = dict(token=TOKEN, topics=topics[:], data=data, event="erc20_transfer", log_index=index,
                   to=recipient, amount_raw=str(n), decimals=6, amount=amount(n), symbol="USDC")
        row["from"] = PAYOR
        report["logs"].append(row)
    total = dict(token=TOKEN, decimals=6, symbol="USDC", transfer_count=3,
                 total_raw=str(sum(amounts)), total_amount=amount(sum(amounts)))
    report["transfer_summary"] = dict(transfer_count=3, unknown_log_count=0, by_token=[total],
                                      note="Fictional values. Gross transfers only.")
    return report, receipt


def observed(index=81):
    # Numbers and hashes are deliberately fictional. Real tags stay with the buyer.
    charge = dict(chain=CHAIN, asset=TOKEN, tx=FEE, log_index=index, verified=True)
    return dict(order="3"*64, terms="4"*64, authorization="5"*64, target=TARGET,
                input_hash="6"*64, charge=charge, settlement="confirmed", delivered=False)


def run():
    report, receipt = example()
    logs = compare_report(encoded(report), encoded(receipt), target=TARGET, block_hash=BLOCK,
                          chain=CHAIN, finalized=True)
    first, second = observed(), observed(82)
    second.update(authorization="7"*64, terms="8"*64, delivered=True)
    return dict(subject=logs, local_example_only=recovery_request([first, second]),
                authorized_actions=[])


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
