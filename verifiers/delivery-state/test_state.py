"""Run locally with python3 -IB test_state.py. All examples are invented."""
import copy
import importlib.util
import itertools
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("ag_state", HERE/"state.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)
EXAMPLE = json.loads((HERE/"example.json").read_bytes())
WAIT = EXAMPLE["body"]
STATUS = dict(WAIT, terminal=True, deliveryStatus="delivered",
              delivery={"status":"delivered", "reference":None, "errorCode":None})
BUY = dict(STATUS, delivery={"success":True, "response":{"ok":True}, "retryable":False})
INVOICE = {"status":"complete", "delivery_status":"all_delivered"}
PAID = {"status":"paid", "payment":{"status":"paid"}, "result":{"score":7}}
REPORTS = {"shop_status":STATUS, "shop_buy":BUY, "invoice_status":INVOICE, "verdict":PAID}


class Delivery(unittest.TestCase):
    def outcome(self, profile, code, body):
        old = copy.deepcopy(body)
        label = mod.inspect_reply(profile, code, body)
        self.assertEqual(old, body)
        self.assertEqual(label["decision"], "hold")
        self.assertIs(label["payment_verified"], False)
        self.assertIs(label["delivery_verified"], False)
        self.assertEqual(label["authorized_actions"], [])
        return label["observation"]

    def test_paid_pending(self):
        for k in ("shop_buy","shop_status"):
            self.assertEqual(self.outcome(k,202,WAIT), "delivery_pending")
            self.assertEqual(self.outcome(k,200,WAIT), "conflict")

    def test_report_is_only_a_claim(self):
        for k,body in REPORTS.items():
            self.assertEqual(self.outcome(k,200,body), "result_reported")
            for c in (100,201,202,204,302,400,402,404,409,429,500,504):
                self.assertNotEqual(self.outcome(k,c,body), "result_reported")

    def test_wrong_profile(self):
        for correct,body in REPORTS.items():
            for k in mod.PROFILES:
                if k != correct:
                    self.assertNotEqual(self.outcome(k,200,body), "result_reported")

    def test_invoice_acceptance(self):
        for code in (200,202):
            self.assertEqual(self.outcome("invoice_pay",code,{"accepted":True}), "payment_accepted")
        for val in (False,1,0,"true",None,True):
            self.assertNotEqual(self.outcome("invoice_pay",200,dict(INVOICE,accepted=val)), "result_reported")
        self.assertNotEqual(self.outcome("invoice_status",200,{"status":"complete"}),"result_reported")

    def test_shop_table(self):
        n = reports = waiting = 0
        for k,code,end,paid,state,detail in itertools.product(
                ("shop_buy","shop_status"), (200,202,404,409), (True,False,None,1,"true"),
                ("settled","pending","failed"), ("delivered","pending","failed",None),
                (None,BUY["delivery"],STATUS["delivery"],{"status":"failed"})):
            original = dict(WAIT,terminal=end,paymentStatus=paid,deliveryStatus=state,delivery=detail)
            label = self.outcome(k,code,original)
            match = BUY if k == "shop_buy" else STATUS
            self.assertEqual(label == "result_reported", code == 200 and end is True and
                             paid == "settled" and state == "delivered" and detail == match["delivery"])
            self.assertEqual(label == "delivery_pending", code == 202 and end is False and
                             paid == "settled" and state == "pending" and detail is None)
            reports += label == "result_reported"
            waiting += label == "delivery_pending"
            n += 1
        self.assertEqual((n,reports,waiting), (1920,2,2))

    def test_shop_failure(self):
        for name in ("failed", "paid_not_delivered"):
            state = dict(WAIT,terminal=True,deliveryStatus=name)
            self.assertEqual(self.outcome("shop_status",200,state),"delivery_exception")
            self.assertEqual(self.outcome("shop_status",200,dict(STATUS,deliveryStatus=name)), "conflict")

    def test_mixed_states(self):
        for k,body in REPORTS.items():
            for change in ({"error":"failed"},{"errorCode":0},{"success":0},{"terminal":1},{"accepted":False}):
                self.assertNotEqual(self.outcome(k,200,dict(body,**change)),"result_reported")
        for k,body in (("shop_buy",BUY), ("shop_status",STATUS)):
            for d in ({"errorCode":"X"},{"retryable":1},{"success":1},{"status":"waiting"}):
                x = dict(body,delivery=dict(body["delivery"],**d))
                self.assertEqual(self.outcome(k,200,x),"conflict")
        for d in ({"status":"failed"},{"payment":{"status":"error"}},{"result":{}},{"result":{"error":"x"}}):
            self.assertNotEqual(self.outcome("verdict",200,dict(PAID,**d)), "result_reported")

    def test_presentation_ignored(self):
        for state in (WAIT,STATUS):
            for marker in ("success","cancel","denied",None,{"text":"unknown"}):
                s = dict(state,presentation=marker,userConfirmation="unknown",nextAction="unknown")
                for code in (200,202,404):
                    self.assertEqual(mod.inspect_reply("shop_status",code,s),
                                     mod.inspect_reply("shop_status",code,state))

    def test_missing_and_ambiguous(self):
        for k,body in REPORTS.items():
            for key in set(body)-{"presentation","userConfirmation"}:
                sub = dict(body)
                del sub[key]
                self.assertNotEqual(self.outcome(k,200,sub), "result_reported")
        for v in (None,True,200.0,"200",1999,99):
            self.assertEqual(self.outcome("verdict",v,PAID),"invalid")
        self.assertEqual(self.outcome("unknown",200,PAID),"invalid")

    def test_malformed_bytes(self):
        for raw in (b"",b'{',b"\xff",b'[]',b'{}{}',b'{"t":true,"t":true}',
                    b'{"obj":{"key":1,"\\u006bey":2}}', b'{"x":NaN}', b'{"x":Infinity}',
                    b'{"x":1e500}', b'{"x":"\\ud800"}', b'{"x":'+b"8"*129+b"}",
                    b"["*1200+b"]"*1200, b" "*(mod.LIMIT+1)):
            self.assertEqual(mod.inspect_bytes("shop_buy",200,raw)["observation"],"invalid")

    def test_cli_privacy(self):
        value = dict(EXAMPLE,body=dict(WAIT,extra="NEVER-ECHO-THIS"))
        for data,code in ((json.dumps(value).encode(),0),
                          (b'{"profile":"NEVER-ECHO-THIS","http":202,"body":{}}',2),
                          (b'{"http":200,"http":202,"profile":"verdict","body":{}}',2),
                          (b'{"bad":"NEVER-ECHO-THIS"}',2)):
            p = subprocess.run([sys.executable,"-IB",str(HERE/"state.py")],
                               input=data,capture_output=True,timeout=5)
            self.assertEqual(p.returncode,code)
            self.assertFalse(p.stderr)
            self.assertNotIn(b"NEVER-ECHO-THIS",p.stdout)
            self.assertEqual(json.loads(p.stdout)["observation"],"invalid" if code else "delivery_pending")


if __name__ == "__main__":
    unittest.main()
