"""Print two imaginary orders and one observation to pipe into the CLI."""
import copy
import hashlib
import json

PROXY = "0x4020a4f3b7b90cca423b9fabcc0ce57c6c240002"
TOKEN = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
SETTLED = "0x97088ec3606cfe8cc112180570d03fcde05f9b8e1bfef8e27784eaf5dd5691b6"
CALL = "0xff11e7b4"
BLOCK = "0x" + "bb"*32
TX = "0x" + "cc"*32
SENDER = "0x" + "33"*20


def word(n):
    return f"{n:064x}"


def order(nonce):
    return dict(network="eip155:8453", token=TOKEN, cap="5000000", nonce=str(nonce),
                valid_after="990", deadline="1200", payer="0x"+"11"*20,
                pay_to="0x"+"22"*20, facilitator=SENDER)


def input_data(fields, tail=""):
    # Deliberately meaningless, zero-filled bytes in the dynamic region.
    return CALL + fields[2:] + word(320) + word(65) + "00"*96 + tail


def record(saved, actual, tx=TX, ordinal=1, index=7):
    owner = saved["payer"]
    seller = saved["pay_to"]
    payload = [int(saved["token"], 16), int(saved["cap"]), int(saved["nonce"]),
               int(saved["deadline"]), actual, int(owner, 16), int(seller, 16),
               int(SENDER, 16), int(saved["valid_after"])]
    fields = "0x" + "".join(word(n) for n in payload)
    call = input_data(fields)
    projected = dict(tx=tx, index=hex(ordinal), block="0xa", block_hash=BLOCK,
                     contract=PROXY, sender=SENDER, selector=CALL, fields=fields,
                     input_sha=hashlib.sha256(bytes.fromhex(call[2:])).hexdigest())
    where = dict(transactionHash=tx, transactionIndex=hex(ordinal), blockHash=BLOCK, blockNumber="0xa")
    transfer = dict(**where, removed=False, address=saved["token"], logIndex=hex(index),
                    topics=[TRANSFER, "0x"+word(payload[5]), "0x"+word(payload[6])],
                    data="0x"+word(actual))
    event = dict(**where, removed=False, address=PROXY, logIndex=hex(index+1),
                 topics=[SETTLED], data="0x")
    receipt = dict(**where, status="0x1", to=PROXY, logs=[transfer, event])
    receipt["from"] = SENDER
    return dict(transaction=projected, receipt=receipt,
                block=dict(number="0xa", hash=BLOCK, timestamp=hex(1000)))


def packet():
    orders = [order(60), order(61)]
    view = dict(chain_id="0x2105",
                finalized=dict(number="0x10", hash="0x"+"dd"*32, timestamp=hex(1010)),
                settlements=[record(orders[1], 375000)])
    return dict(orders=orders, first=view, second=copy.deepcopy(view))


if __name__ == "__main__":
    print(json.dumps(packet(), separators=(",", ":")))
