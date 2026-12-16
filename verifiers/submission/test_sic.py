import unittest

from check_sic import HERE, example, json, screen, wire
from agentguild_sic import DENY, STATES, lookup

DATA = json.loads((HERE / "sic.json").read_bytes())
OFFER, A, B = [DATA[k] for k in ("offer", "first", "second")]
T, E = A["block_time"], OFFER["deadline"]
SELF = "0x" + "22"*20
OTHER = "0x" + "33"*20


def fields(state=5, **updates):
    words = [int(A["result"][i:i+64], 16) for i in range(2, 706, 64)]
    names = "poster worker amount end posted sent fee status spec result dispute".split()
    values = dict(zip(names, words))
    values["status"] = state
    if 1 <= state <= 4:
        values["amount"] = OFFER["gross_atomic"]
    if state in (1, 8):
        values["worker"] = 0
    if state in (1, 2, 6, 8):
        values.update(sent=0, result=0)
    if state in (4, 7):
        values.update(dispute=77)
    values.update(updates)
    return "0x" + "".join(format(values[k], "064x") for k in names)


class WorkerCheck(unittest.TestCase):
    def check(self, why, decision="recheck", *, first=None, second=None, result=None, **overrides):
        a, b = dict(A), dict(B)
        if result is not None:
            a["result"] = b["result"] = result
        d = screen(wire(a) if first is None else first, wire(b) if second is None else second,
                   **(OFFER | overrides))
        self.assertEqual((d["decision"], d["reason"]), (decision, why))
        self.assertTrue(all(d[k] is False for k in DENY))
        self.assertEqual("recheck_before" in d, decision == "review")
        return d

    def test_future_deadline(self):
        self.assertGreater(E, OFFER["now"])
        self.assertEqual(example(), self.check("closed", "skip"))
        self.assertEqual(lookup(42, A["height"]), A["params"])

    def test_terminal(self):
        for status in (5, 6, 7, 8):
            row = fields(status, end=T-60)
            self.assertEqual(self.check("closed", "skip", result=row,
                             deadline=T-60)["state"], STATES[status])

    def test_full_dispute_outcomes(self):
        for status in (5, 6):
            row = fields(status, sent=T-1, result=22, dispute=15)
            self.check("closed", "skip", result=row)
        self.check("invalid_refund_time", result=fields(6))
        self.check("invalid_submission", result=fields(6, dispute=15))
        self.check("missing_dispute", result=fields(7, dispute=0))

    def test_reserved(self):
        for status in (3, 4):
            self.check("already_submitted", "skip", result=fields(status), worker=SELF)
        row = fields(2)
        self.check("worker_unknown", result=row)
        self.check("assigned_elsewhere", "skip", result=row, worker=OTHER)
        self.check("check_assignment_locally", "review", result=row, worker=SELF)

    def test_not_an_assignment(self):
        answer = self.check("unreserved", "review", result=fields(1))
        self.assertEqual(answer["recheck_before"], T+1799)
        self.check("own_post", result=fields(1), worker=OFFER["poster"])

    def test_exclusive_local_buffer(self):
        bound = OFFER["now"]+OFFER["clock_error"]+OFFER["work_seconds"]+OFFER["buffer_seconds"]
        for diff in range(-3, 4):
            why = ("unreserved", "review") if diff > 0 else ("insufficient_time", "skip")
            d = self.check(*why, result=fields(1, end=bound+diff), deadline=bound+diff)
            if diff > 0:
                self.assertEqual(d["recheck_before"], OFFER["now"]+diff)

    def test_binding(self):
        self.check("different_call", task_id=43)
        self.check("different_offer", poster=OTHER)
        self.check("different_offer", spec_hash="0x" + "ab"*32)
        self.check("different_offer", fee_bps=51)
        self.check("different_offer", deadline=E+1)
        self.check("different_amount", gross_atomic=100, result=fields(1))
        self.check("closed", "skip", gross_atomic=100)

    def test_same_task_different_view(self):
        self.check("different_result", first=wire(dict(A, result=fields(1))))
        for view in (dict(A, block_hash="0x"+"aa"*32), dict(A, block_time=T+1),
                     dict(A, height=5, params=lookup(42, 5))):
            self.check("different_block", second=wire(view))

    def test_call(self):
        for patch in (dict(params=lookup(41, A["height"])), dict(chain=1),
                      dict(params=[dict(A["params"][0], to=OTHER), A["params"][1]]),
                      dict(params=[A["params"][0], "latest"]), dict(height=A["height"]+1)):
            self.check("different_call", second=wire(B | patch))
        self.check("invalid_view", second=wire(dict(B, id=1)))
        self.check("invalid_block", second=wire(dict(B, block_hash="0x"+"00"*32)))

    def test_bad_words(self):
        for n in (0, 9, 256):
            self.check("invalid_fields", result=fields(n))
        for patch in (dict(fee=100), dict(poster=0), dict(spec=0), dict(worker=2**160),
                      dict(posted=T+1), dict(end=T-800000)):
            self.check("invalid_fields", result=fields(5, **patch))
        self.check("invalid_assignment", result=fields(1, worker=2))
        self.check("invalid_assignment", result=fields(2, worker=0))
        self.check("invalid_assignment", result=fields(2, worker=int(OFFER["poster"],16)))
        self.check("invalid_balance", result=fields(5, amount=1))
        self.check("invalid_balance", result=fields(2, amount=0))
        self.check("invalid_submission", result=fields(3, result=0))
        self.check("invalid_submission", result=fields(3, sent=T+5))
        self.check("unexpected_submission", result=fields(1, sent=5))
        self.check("invalid_dispute", result=fields(3, dispute=6))

    def test_no_numeric_coercion(self):
        for k in ("now", "max_age", "clock_error", "work_seconds", "buffer_seconds"):
            for v in (True, -1, 1.0, "1", None):
                self.check("invalid_policy", **{k:v})
        for k in ("deadline", "gross_atomic", "fee_bps"):
            self.check("invalid_offer", **{k:True})
        self.check("invalid_offer", worker="0x"+"00"*20)
        for v in (True, "42", 0, 2**256):
            self.check("invalid_id", task_id=v)

    def test_block_and_observation_time(self):
        self.check("stale_or_future", now=T+1799)
        self.check("closed", "skip", now=T+1798)
        self.check("stale_or_future", now=T+1021)
        self.check("stale_or_future", first=wire(dict(A, observed=T-1)))

    def test_bad_encoding(self):
        for value in (b"{", b"\xff", b'{"k":1,"k":1}', b'{"a":1.0}', b"NaN", b"[" * 3900):
            self.check("invalid_json", first=value)
        for value in (b"", object(), bytes(4097), A, "bytes"):
            self.check("invalid_bytes", first=value)
        for value in ("0x", "0x"+"00"*352, "0x"+"F"*704, "0x"+"aa"*351, 1):
            self.check("invalid_result", result=value)


if __name__ == "__main__":
    unittest.main()
