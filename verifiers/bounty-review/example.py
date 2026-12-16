"""Build a fictional two-reader case for one selection, two labels, two clocks."""
from copy import deepcopy
from pathlib import Path
import json
import sys

from eth_abi import encode

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_bounty_review as ag


def abi(types, data):
    return "0x" + encode(types, data).hex()


def number(i):
    return abi(["uint256"], [i])


def fictional(creator=False):
    """Fictional metadata, not a real transaction. No network, funds or order."""
    receiver = "0x" + "33"*20
    owner = "0x" + "44"*20
    nobody = "0x" + "00"*20
    scope = dict(chain=8453, escrow=ag.ESCROW, job=73, tx="0x"+"12"*32,
                 winner=receiver, amount_wei="60", before_utc=105)
    board = dict(jobId=73, contractAddress=ag.ESCROW, awardTxHash=scope["tx"],
                 status="AWARDED", winner=receiver, settledAt=108, submissionCount=2,
                 submissions=[dict(submissionId=1, hunter=receiver, onChainStatus="Prepared",
                                   paidWinner=True, finalizedAt=None),
                              dict(submissionId=2, hunter=receiver, onChainStatus="PassedPaid",
                                   paidWinner=True, finalizedAt=108)])
    block = dict(hash="0x"+"34"*32, timestamp=hex(100), number=hex(61))
    last = dict(hash="0x"+"56"*32, timestamp=hex(140), number=hex(81))
    common = dict(blockHash=block["hash"], blockNumber=block["number"],
                  transactionHash=scope["tx"], transactionIndex="0x5")

    def event(idx, topics, data):
        return dict(common, logIndex=hex(idx), address=ag.ESCROW, topics=topics,
                    data=data, removed=False)

    recipient = abi(["address"], [receiver])
    if creator:
        first = event(8, [ag.CREATOR, number(73), number(2), recipient], number(60))
    else:
        first = event(8, [ag.FINAL, number(73), number(2)],
                      abi(["bool", "bool", "uint256", "uint256", "string"],
                          [True, True, 90, 10, "fictional"]))
    receipt = dict(common, status="0x1",
                   logs=[first, event(9, [ag.PAYOUT, number(73), recipient], number(60))])
    receipt["logsBloom"] = ag.logs_bloom(receipt["logs"])
    job = (owner, "fixture", 1, 80, 0, 20, 500, 1, receiver, 3, nobody, 60, 60,
           0, (0, 0, 0, 0))

    def submission(hunter, status, submitted):
        passed = status == 3
        return (hunter, "fixture", "0x"+"77"*20, bytes(32), status,
                90 if passed and not creator else 0, 10 if passed and not creator else 0,
                submitted, 100 if passed else 0, 0, 0, hunter)

    table = [submission("0x"+"88"*20, 0, 40), submission(receiver, 0, 50),
             submission(receiver, 3, 63)]

    def observation(name, shape, value):
        data = ag.topic(name+"(uint256)")[:10]+number(73)[2:]
        return dict(method="eth_call", params=[dict(to=ag.ESCROW, data=data), last["number"]],
                    result=abi([shape], [value]))

    a = dict(reader="one", chainId=hex(8453), block=block, snapshot=last, receipt=receipt,
             bounty=observation("getBounty", ag.BOUNTY, job),
             submissions=observation("getSubmissions", ag.ROWS, table))
    b = dict(deepcopy(a), reader="two")
    return dict(scope=scope, board=board, views=[a, b])


if __name__ == "__main__":
    result = {}
    for name, by_creator in [("jury", False), ("creator", True)]:
        doc = fictional(by_creator)
        pin = ag.digest(doc["scope"])
        observed = ag.review(ag.canon(doc), pin)
        result[name] = observed
    print(json.dumps(result, indent=2))
