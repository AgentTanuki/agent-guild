"""Two workers hold the same history. Only one has this acceptance."""
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sdk.agentguild_retained_ack import capture, review, _receipt
from sdk.agentguild_refund_witness import Request, advance, authenticate, initialize
from test_witness import contract, items, pin


def run():
    with TemporaryDirectory() as folder:
        path = Path(folder) / "example.db"
        reg = contract()
        keys = {pin("one"): b"a"*32, pin("two"): b"b"*32}
        initialize(path, reg)
        head = reg.empty
        for count in (2, 3, 4):
            q = Request(pin("one" if count != 4 else "two"), pin(str(count)), head,
                        items(reg, (1, 1, 2, 1)[:count]))
            tag = authenticate(reg, q, keys[q.writer])
            head = advance(path, reg, q, tag, keys=keys).current_head
            if count == 3:
                original = q
        archive = capture(path, reg)
        snapshot = archive.snapshot
        # In real use authenticate and preserve this separately BEFORE the loss.
        trusted = snapshot.commitment
        other = replace(original, writer=pin("two"))
        proof = archive.prove(reg, original)
        if archive.prove(reg, other) is not None:
            raise ValueError("wrong writer")
    # The temporary database is gone. The example retains a separate copy.
    output = []
    for who, proposal in (("one", original), ("two", other)):
        for now in (99, 100, 101):
            r = review(reg, proposal, snapshot, archive.prove(reg, proposal),
                       trusted_commitment=trusted, now_ms=now, cache_end_ms=100)
            output.append(dict(worker=who, time_ms=now, **asdict(r)))
    return dict(synthetic=True, snapshot=asdict(snapshot), separate_test_pin=trusted,
        candidate_receipts=[_receipt(reg, q) for q in (original, other)], proof=asdict(proof),
        reviews=output)


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
