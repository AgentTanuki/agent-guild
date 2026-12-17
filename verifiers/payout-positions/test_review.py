"""Small cases, exhaustive three-row permutations, strict syntax and failure tests."""
from copy import deepcopy
from itertools import permutations, product
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review import example, examples, compare_review, review_record, request, LIMIT, HEADER


def encode(payload):
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode()


def guard(test, result):
    for k in ("carries_approval", "authorizes_release", "authorizes_payment",
              "authorizes_refund", "authorizes_replay"):
        test.assertIs(result[k], False)


class Review(unittest.TestCase):
    def setUp(self):
        book, first, record = example()
        self.book, self.first, self.review = book, first, record
        self.base = dict(snapshot=book, original_text=first, review=record)
        self.pin = review_record(book, first, record)
        self.digest = self.pin["record_sha256"]
        self.d = dict(**self.base, retained_sha256=self.digest, as_of=121,
                      current_text=first, active=True)

    def check(self, expected=None, **kwargs):
        result = compare_review(**{**self.d, **kwargs})
        guard(self, result)
        if expected:
            self.assertEqual(result["state"], expected)
        return result

    def hold(self, reason=None, **kwargs):
        result = self.check("hold", **kwargs)
        if reason:
            self.assertEqual(result["reason"], reason)
        self.assertFalse({"current", "original", "evidence", "record_sha256"} & result.keys())

    def test_public_examples(self):
        answers = examples()
        for a in answers.values():
            guard(self, a)
        self.assertEqual([r["state"] for r in answers.values()],
                         ["record", "unchanged", "encoding_changed", "reviewed_row_changed", "hold"])
        self.assertEqual(self.digest, "50fedbc7d4e1b8522cc66fb9ffcb34f7c9bfd96830f2f2fe23d423dddb97f872")

    def test_exchange(self):
        d = examples()["exchanged"]
        self.assertEqual((d["original"]["block_index"], d["current"]["block_index"]), (13,14))
        self.assertEqual(d["prior_event_now_at"], "y")
        self.assertEqual(d["changed_row_ids"], 2)
        self.assertNotEqual(d["current_links_sha256"], self.pin["evidence"]["links_sha256"])

    def test_encoding_invariance(self):
        for value in (self.first.replace("\n","\r\n"), self.first.rstrip(),
                      self.first.replace("\nx,", '\n"x",'), self.first.replace("block,13", "receipt,1")):
            obs = self.check("encoding_changed", current_text=value)
            self.assertEqual(obs["changed_row_ids"], 0)
            self.assertEqual(obs["current_links_sha256"], self.pin["evidence"]["links_sha256"])
            self.assertNotEqual(obs["current_export_sha256"], self.pin["evidence"]["export_sha256"])

    def test_lost_row_id(self):
        obs = self.check("reviewed_row_missing", current_text=self.first.replace("\nx,", "\nnew,"))
        self.assertIsNone(obs["current"])
        self.assertEqual(obs["prior_event_now_at"], "new")

    def test_new_neighbour(self):
        obs = self.check("other_rows_changed", current_text=self.first.replace("\ny,", "\nm,"))
        self.assertEqual(obs["prior_event_now_at"], "x")

    def test_reencoded_original_is_a_different_record(self):
        self.hold("record_mismatch", original_text=self.first.rstrip())

    def test_current_review_required(self):
        for flag in (1, 0, "true", {}, None, False):
            self.hold("inactive_review", active=flag)

    def test_window(self):
        for t in (100, 103, 139):
            self.check("unchanged", as_of=t)
        for t in (0, 99, 140, 141, -1, "100", 100.0, True, False, 2**53):
            self.hold("outside_window", as_of=t)

    def test_invalid_window(self):
        for delta in (dict(not_before=140), dict(expires=90), dict(expires=2**53),
                      dict(not_before=False), dict(not_before=-5), dict(not_before=99.0)):
            self.hold("review_window", review={**self.review, **delta})

    def test_swap_issuer_scope_or_decision(self):
        for k,v in (("issuer","agent2"),("scope_sha256","f"*64),("row","y"),
                    ("decision","d2"),("not_before",99),("expires",150)):
            self.hold("record_mismatch", review={**self.review, k:v})

    def test_no_retained_digest(self):
        for value in ("f",self.digest.upper(),None,False,[],32):
            self.hold("missing_record", retained_sha256=value)
        self.hold("record_mismatch", retained_sha256="f"*64)

    def test_different_evidence(self):
        for name in ("chain","asset","unit","block"):
            replacement = deepcopy(self.book)
            if name != "block":
                replacement[name] = "new"
            replacement["receipts"][0][name] = "new"
            self.hold("record_mismatch", snapshot=replacement)

    def test_changed_context_cannot_replace_original(self):
        for key in self.review:
            self.hold("shape", review={k:v for k,v in self.review.items() if k!=key})
        self.hold("shape",review={**self.review,"allow":True})
        self.hold("missing_original_row",review={**self.review,"row":"missing"})
        self.hold("scope_digest",review={**self.review,"scope_sha256":"abc"})

    def test_original_metadata_copied(self):
        self.review["decision"]="later"
        self.assertEqual(self.pin["evidence"]["review"]["decision"],"d1")

    def test_receipt_not_verified(self):
        for field in ("final","complete","success"):
            for v in (1,False,"yes"):
                bad=deepcopy(self.book)
                bad["receipts"][0][field]=v
                self.hold("receipt_unverified",snapshot=bad)

    def test_unbalanced_original(self):
        self.book["due"]["R"]+=1
        self.hold("totals_differ")

    def test_nonunique_link(self):
        self.hold("repeated_event",current_text=self.first.replace("receipt,2","receipt,1"))
        self.hold("duplicate_row",current_text=self.first.replace("\ny,", "\nx,"))
        self.hold("incomplete_export",current_text=self.first.split("y,R")[0])

    def test_unknown_aliases(self):
        for replacement in ("", "=x", "é", "x "*3, "a"*81, "X\x00", "A\nB", "-1", "+A"):
            self.hold(current_text=self.first.replace("\nx,", "\n"+replacement+","))
        self.hold("header",current_text=self.first.replace("row,","row_id,"))

    def test_cross_order(self):
        branch=deepcopy(self.book)
        branch["receipts"][0]["logs"][-1]["order"]="S"
        branch["due"]={"R":375,"S":375}
        self.hold("event_mismatch", snapshot=branch)

    def test_api_matches_cli(self):
        self.assertEqual(request("--record",encode(self.base)),self.pin)
        self.assertEqual(request("--compare",encode(self.d)),self.check("unchanged"))

    def test_parse_safety(self):
        first=encode(self.d)
        for wire in (first+b"{}", first[:-1]+b',"active":false}',b"1.5",b"-0",b"NaN",b"null",
                     b"["*2000+b"]"*2000, b"1"*79,b"\xff",b"\x00",first.decode(),b" "* (LIMIT+1),
                     first.replace(b'375',b'375.0',1),first.replace(b'375',b'Infinity',1),
                     first.replace(b'"review":{',b'"review":{"row":"x",',1),
                     first.replace(b'"review":',b'"unexpected":0,"review":',1)):
            r = request("--compare",wire)
            self.assertEqual(r["state"],"hold")
            guard(self,r)

    def test_reverse_wrong_requests(self):
        for mode,body in (("--record",self.d),("--compare",self.base),("run",self.base)):
            r=request(mode,encode(body))
            self.assertEqual(r["state"],"hold")
            guard(self,r)

    def test_published_exchange(self):
        service=json.loads((Path(__file__).with_name("service.json")).read_bytes())
        self.assertEqual(service["csv_header"]+"\n", HEADER)
        self.assertEqual(service["cli"]["stdin_limit_bytes"], LIMIT)
        guard(self,service)
        vector=service["synthetic"]
        self.assertEqual(vector["record"],self.base)
        old=request("--record",encode(vector["record"]))
        self.assertEqual(old["evidence"]["schema"],service["schema"])
        self.assertEqual(old["record_sha256"],vector["compare_fields"]["retained_sha256"])
        d={**vector["record"],**vector["compare_fields"]}
        self.assertEqual(request("--compare",encode(d)),vector["expected"])
        self.assertEqual(vector["expected"], examples()["exchanged"])

    def test_exhaustive_aliases_and_permutations(self):
        self.book["receipts"][0]["logs"].append(dict(block_index=15, order="R",atomic=375))
        self.book["due"]["R"]=1125
        first = self.first + "z,R,s,block,15,ok,375\n"
        prior = review_record(self.book, first, self.review)
        digest = prior["record_sha256"]
        checks=0
        for assigned in permutations(range(3)):
            for order in permutations(range(3)):
                for relative in product((False,True), repeat=3):
                    now = HEADER
                    for n in order:
                        kind = "receipt" if relative[n] else "block"
                        i = assigned[n] + (1 if relative[n] else 13)
                        now += f"{'xyz'[n]},R,s,{kind},{i},ok,375\n"
                    obs = self.check(original_text=first, current_text=now, retained_sha256=digest)
                    changed = sum(i!=j for i,j in enumerate(assigned))
                    if assigned[0] != 0:
                        expected="reviewed_row_changed"
                    elif changed:
                        expected="other_rows_changed"
                    else:
                        expected="unchanged" if first==now else "encoding_changed"
                    self.assertEqual(obs["state"],expected)
                    self.assertEqual(obs["prior_event_now_at"],"xyz"[assigned.index(0)])
                    self.assertEqual(obs["changed_row_ids"],changed)
                    self.assertEqual(obs["current"]["block_index"],13+assigned[0])
                    self.assertEqual(obs["current_links_sha256"]==prior["evidence"]["links_sha256"],
                                     changed==0)
                    checks+=1
        self.assertEqual(checks,288)

    def test_same_index_on_distinct_blocks(self):
        a = self.book["receipts"][0]
        a["logs"].pop()
        self.book["receipts"].append(dict(deepcopy(a),tx="t",block="red"))
        old = self.first.replace("s,receipt,2","t,receipt,1")
        now = old.replace("s,block","t,block").replace("t,receipt","s,receipt")
        pin = review_record(self.book, old, self.review)
        obs = self.check("reviewed_row_changed", original_text=old, current_text=now,
                         retained_sha256=pin["record_sha256"])
        self.assertEqual(obs["current"],dict(tx="t",block_index=13))
        self.assertEqual(obs["prior_event_now_at"],"y")

    def test_wrong_party_context_changes_digest(self):
        prior = self.pin["record_sha256"]
        for value in ("0"*64,"a"*64,"f"*64):
            new = review_record(self.book,self.first,dict(self.review,scope_sha256=value))
            self.assertNotEqual(new["record_sha256"],prior)

    def test_relabel_same_receipt(self):
        before = deepcopy(self.book)
        before["receipts"][0]["logs"][0]["block_index"]=9
        self.hold("index_order",snapshot=before)
        before=deepcopy(self.book)
        before["receipts"][0]["logs"].append(dict(block_index=15,unrelated=True))
        self.hold("record_mismatch",snapshot=before)

    def test_opaque_labels(self):
        prior_text=self.first.replace("\nx,", "\n05,").replace("\ny,", "\n5,")
        r=dict(self.review,row="05")
        pin=review_record(self.book, prior_text, r)
        new=prior_text.replace("block,13","block,14").replace("receipt,2","receipt,1")
        obs=self.check("reviewed_row_changed", review=r, original_text=prior_text,current_text=new,
                       retained_sha256=pin["record_sha256"])
        self.assertEqual(obs["prior_event_now_at"], "5")

    def test_non_strings(self):
        for v in (True, {}, [], 51, None):
            self.hold("csv",current_text=v)
            self.hold("csv",original_text=v)
            self.hold("shape",review=v)
            self.hold("shape",snapshot=v)

    def test_no_extra_issuer_claims(self):
        self.hold("shape",review={**self.review, "authenticated": True})
        self.hold("shape",snapshot={**self.book, "regenerate_pin": True})

    def test_json_object_order(self):
        normalized=json.dumps(self.d,sort_keys=True).encode()
        self.assertEqual(request("--compare",normalized),self.check("unchanged"))

    def test_no_numeric_normalization(self):
        for v in ("0375","375.00","375e0","375 ","+375","375_0","\ud800"):
            self.hold("amount",current_text=self.first.replace("375",v))

    def test_seven_same_value_events_and_an_extra_alias(self):
        logs = [dict(block_index=70, unrelated=True)]
        logs.extend(dict(block_index=71+i, order="R", atomic=375) for i in range(7))
        self.book["receipts"][0]["logs"] = logs
        self.book["due"]["R"] = 7 * 375
        names = "xyzabcd"
        rows = [f"{v},R,s,block,{71+i},ok,375\n" for i, v in enumerate(names)]
        old = HEADER + "".join(rows)
        pin = review_record(self.book, old, self.review)
        args = dict(original_text=old, retained_sha256=pin["record_sha256"])
        self.hold("repeated_event", **args,
                  current_text=old+"extra,R,s,receipt,1,ok,375\n")
        for i in range(7):
            for j in range(i+1, 7):
                copy = rows[:]
                copy[i] = f"{names[i]},R,s,block,{71+j},ok,375\n"
                copy[j] = f"{names[j]},R,s,receipt,{i+1},ok,375\n"
                now = HEADER + "".join(copy)
                moved = i == 0
                result = self.check("reviewed_row_changed" if moved else "other_rows_changed",
                                    **args, current_text=now)
                self.assertEqual(result["changed_row_ids"], 2)
                self.assertEqual(result["prior_event_now_at"], names[j] if moved else names[0])


if __name__ == "__main__":
    unittest.main()
