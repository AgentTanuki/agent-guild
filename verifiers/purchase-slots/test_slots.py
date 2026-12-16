import unittest
from example import (FIRST, NEED, TERMS, REQUEST, Hold, PurchaseJournal, TemporaryDirectory,
                     Path, bind, compete, create, digest, match, replace, asyncio)


class Slots(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "db"
        self.identity = PurchaseJournal.create(self.path)
        self.plan = create(self.identity)

    def test_race(self):
        self.assertEqual(compete(True), dict(first_wave=8, after_restart=1, distinct_sample=1, issuer_calls=10))
        self.assertEqual(compete(False), dict(first_wave=1, after_restart=0, distinct_sample=1, issuer_calls=2))

    def test_identity(self):
        key, req, terms = match(self.plan)
        self.assertEqual((req, terms), (REQUEST, TERMS))
        self.assertNotEqual(key, match(self.plan, sample=1)[0])
        for k in ("principal", "task"):
            self.assertNotEqual(key, match(replace(self.plan, **{k: digest(b"other")}))[0])
        reversed_plan = replace(self.plan, slots=self.plan.slots[::-1])
        self.assertEqual(reversed_plan.digest(), self.plan.digest())
        self.assertEqual(match(self.plan), match(reversed_plan))

    def test_unknown_or_amount(self):
        for x in (True, False, None, -1, 2, 2.0, 128, "0"):
            self.assertRaises(Hold, match, self.plan, sample=x)
        for x in ("03000", 3000, 3000.0, "0", "2999", "3001", "3000 ", "3e3", "3000\n"):
            self.assertRaises(Hold, match, self.plan, atomic=x)
        self.assertRaises(Hold, match, self.plan, requirement=digest(b"unplanned"))

    def test_mutations(self):
        for k in ("request", "terms"):
            for x in (None, b"", b"changed", "text", b"r"*1048577):
                self.assertRaises(Hold, match, self.plan, **{k: x})
        for k in ("journal_id", "trusted_digest"):
            for x in ("", digest(b"other"), None):
                self.assertRaises(Hold, match, self.plan, **{k: x})

    def test_plan_limits(self):
        for x in ((), [FIRST], (FIRST,)*129, (FIRST, FIRST),
                  (FIRST, replace(FIRST, atomic="2999")), (False,)):
            self.assertRaises(Hold, replace(self.plan, slots=x).digest)
        self.assertRaises(Hold, replace(self.plan, maximum_atomic="5999").digest)

    def test_clock(self):
        self.assertEqual(match(self.plan, uncertainty=0, finish_by=149), match(self.plan))
        for name, bad in [("finish_by", 149), ("finish_by", 129), ("now", 151),
                          ("uncertainty", -1), ("uncertainty", True), ("finish_by", None)]:
            self.assertRaises(Hold, match, self.plan, **{name: bad})

    def test_new_terms_cannot_create_a_second_intent(self):
        revised = replace(FIRST, terms_sha256=digest(b"new quote"), atomic="5000", valid_until=180)
        later = replace(self.plan, slots=(revised,))
        self.assertRaises(Hold, match, later, trusted_digest=self.plan.digest(), terms=b"new quote",
                          atomic="5000")
        # Even when independently approved as a replacement, the sample was already claimed.
        newer = match(later, terms=b"new quote", atomic="5000")
        original = match(self.plan)
        self.assertEqual(newer[0], original[0])
        log = PurchaseJournal(self.path, self.identity)
        called = []

        async def issue():
            called.append(1)
            return b"fictional credential"

        async def store(_):
            pass

        asyncio.run(log.prepare(*original, issue=issue, persist=store))
        log.finish(*original, b"fictional credential")
        with self.assertRaises(Hold):
            asyncio.run(log.prepare(*newer, issue=issue, persist=store))
        self.assertEqual(called, [1])
