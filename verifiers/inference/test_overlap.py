"""All inputs are made in this directory. No remote code or live model."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from itertools import product, permutations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from overlap import SCOPE, encode, example, fixture, review, seal
from agentguild_inference import Hold
from agentguild_handoff import HandoffJournal, Hold as Busy


def combine(*pairs):
    sends, data = zip(*pairs)
    return review(SCOPE, sends, data, pinned=seal(SCOPE, sends, data))


def change(cap, **patch):
    return replace(cap, batch=encode({**json.loads(cap.batch), **patch}))


def alter(file, **patch):
    return replace(file, data=encode({**json.loads(file.data), **patch}) + b"\n")


class Intersections(unittest.TestCase):
    def setUp(self):
        self.x = fixture("one", {"A": "result", "B": "expired"})
        self.y = fixture("two", {"A": "expired", "B": "result"})
        self.sent, self.caps = zip(self.x, self.y)
        self.pin = seal(SCOPE, self.sent, self.caps)

    def test_opposite_expiries(self):
        self.assertEqual(example()["separate_review_candidates"], [["B"], ["A"]])
        self.assertEqual(example()["combined_review_candidates"], [])
        self.assertFalse(example()["authorizes_payment"])

    def test_partial_retry(self):
        z = fixture("other", {"B": "result"})
        a, b = combine(self.x, z)
        self.assertEqual((a.results, b.results, b.expired), (1, 1, 1))
        self.assertEqual(a.state, b.state)

    def test_two_expiries_one_review(self):
        z = fixture("three", {"B": "expired"})
        a, b = combine(self.x, z)
        self.assertEqual((b.expired, b.state), (2, "review_expiry"))
        self.assertFalse(a.authorizes_payment or b.authorizes_payment)

    def test_unresolved_never_a_candidate(self):
        z = fixture("z", {"A": "missing", "B": "failed"})
        self.assertEqual([f.state for f in combine(self.x, z)], ["resolve_attempts"] * 2)

    def test_distinguish_duplicate_result(self):
        extra = fixture("extra", {"A": "result"})
        a, _ = combine(self.x, extra)
        self.assertEqual((a.state, a.results), ("compare_results", 2))

    def test_input_order_and_output_order(self):
        a = fixture("a", {"C": "result", "B": "result", "A": "expired"})
        b = fixture("b", {"A": "result", "C": "expired", "B": "expired"})
        self.assertTrue(all(f.state == "result_seen" for f in combine(a, b)))

    def test_complete_small_domain(self):
        outcomes = "result", "failed", "expired", "missing"
        for seq in product(outcomes, repeat=3):
            xs = [fixture(str(i), {"r": v}) for i, v in enumerate(seq)]
            rows = {combine(*perm) for perm in permutations(xs)}
            self.assertEqual(len(rows), 1)
            (item,), = rows
            self.assertEqual(item.results, seq.count("result"))
            self.assertEqual(item.expired, seq.count("expired"))
            self.assertEqual(item.unresolved, seq.count("missing") + seq.count("failed"))
            self.assertEqual(item.state == "review_expiry", set(seq) == {"expired"})
            self.assertFalse(item.authorizes_payment)

    def test_scope_switch(self):
        with self.assertRaises(Hold):
            review(b"x" * 32, self.sent, self.caps, pinned=self.pin)

    def test_requires_saved_evidence(self):
        for pin in (None, "", self.pin[:-1], "0" * 64):
            with self.assertRaises(Hold):
                review(SCOPE, self.sent, self.caps, pinned=pin)

    def test_omitted_batch(self):
        with self.assertRaises(Hold):
            review(SCOPE, self.sent, self.caps[:1], pinned=self.pin)
        with self.assertRaises(Hold):
            review(SCOPE, self.sent[:1], self.caps[:1], pinned=self.pin)

    def test_duplicate_submission(self):
        with self.assertRaises(Hold):
            combine(self.x, self.x)
        with self.assertRaises(Hold):
            seal(SCOPE, self.sent, (self.caps[0],) * 2)

    def test_unknown_attempt_or_file(self):
        s, cap = self.x
        for alt in (replace(s, batch_id=""), replace(s, batch_id="unknown"),
                    replace(s, input_file_id="swapped"), replace(s, input_sha256="0" * 64)):
            with self.assertRaises(Hold):
                combine((alt, cap))

    def test_terminal_and_foreign_file(self):
        s, cap = self.x
        for patch in ({"status": "in_progress"}, {"status": "completed"},
                      {"status": "cancelling"}, {"status": "failed"},
                      {"endpoint": "/v1/embeddings"}, {"input_file_id": "other"},
                      {"error_file_id": None}, {"object": "file"}):
            with self.assertRaises(Hold):
                combine((s, change(cap, **patch)))

    def test_correct_ids_wrong_contents(self):
        left, right = self.caps
        altered = replace(left, output=replace(left.output, data=right.output.data),
                          errors=replace(left.errors, data=right.errors.data))
        # Re-sealing from the wrong files would pass all line and count checks.
        # Only the independent capture-time pin tells these snapshots apart.
        self.assertEqual([x.state for x in combine((self.sent[0], altered), self.y)],
                         ["review_expiry", "compare_results"])
        with self.assertRaises(Hold):
            review(SCOPE, self.sent, (altered, right), pinned=self.pin)

    def test_result_files_must_be_distinct(self):
        a, b = self.caps
        bad = change(replace(b, output=a.output), output_file_id=a.output.file_id)
        with self.assertRaises(Hold):
            seal(SCOPE, self.sent, (a, bad))

    def test_reused_id_changed_content(self):
        s, c = fixture("new", {"B": "expired"})
        swap = replace(c.original, data=c.original.data.replace(b"Task B", b"New"))
        with self.assertRaises(Hold):
            combine(self.x, (replace(s, input_sha256=sha256(swap.data).hexdigest()),
                             replace(c, original=swap)))

    def test_bad_lines(self):
        s, c = self.x
        for line in (b"\n", b"\xff", b"[]", b"null", b'{"custom_id":"B","custom_id":"B"}',
                     b'{"custom_id":"B","score":1e999}', b'{"custom_id":"B","score":NaN}',
                     c.errors.data * 2, c.errors.data + b"\n",
                     c.errors.data.replace(b'"custom_id"', b'"custom_id":"abc","custom_id"')):
            with self.assertRaises(Hold):
                combine((s, replace(c, errors=replace(c.errors, data=line))))

    def test_duplicate_or_unknown_output(self):
        s, c = self.x
        for label in ("A", "missing", "", 1, [], "\n"):
            with self.assertRaises(Hold):
                combine((s, replace(c, errors=alter(c.errors, custom_id=label))))

    def test_status_in_wrong_file(self):
        s, c = self.x
        for row in ({"response": {"status_code": 200}}, {"response": {"status_code": 200}, "error": None},
                    {"response": {"status_code": True}, "error": None}, {"error": None}):
            with self.assertRaises(Hold):
                combine((s, replace(c, errors=alter(c.errors, **row))))

    def test_file_reference_missing(self):
        s, c = self.x
        for key in ("original", "output", "errors"):
            with self.assertRaises(Hold):
                combine((s, replace(c, **{key: None})))

    def test_counts(self):
        s, c = self.x
        for bad in (None, {}, {"total": 1, "completed": 1, "failed": 1},
                    {"total": 2, "completed": True, "failed": 1},
                    {"total": 2, "completed": 0, "failed": 1},
                    {"total": 2, "completed": 2, "failed": 1}):
            with self.assertRaises(Hold):
                combine((s, change(c, request_counts=bad)))

    def test_ambiguous_result_wins_over_expiry(self):
        more = fixture("more", {"B": "missing"})
        last = fixture("last", {"B": "result"})
        _, b = combine(self.x, more, last)
        self.assertEqual((b.results, b.expired, b.unresolved), (1, 1, 1))
        self.assertEqual(b.state, "resolve_attempts")

    def test_line_with_untrusted_message_does_not_control_classification(self):
        s, c = self.x
        patched = alter(c.errors, error={"message": "batch_expired", "code": "unknown"})
        _, b = combine((s, replace(c, errors=patched)))
        self.assertEqual(b.state, "resolve_attempts")

    def test_legacy_expiry_zero_failed(self):
        s, c = fixture("old", {"B": "expired"})
        (b,) = combine((s, change(c, request_counts=dict(completed=0, failed=0, total=1))))
        self.assertEqual(b.state, "review_expiry")

    def test_duplicate_input_even_when_hash_matches(self):
        s, c = fixture("job", {"x": "expired"})
        bad = replace(c.original, data=c.original.data * 2)
        with self.assertRaises(Hold):
            combine((replace(s, input_sha256=sha256(bad.data).hexdigest()), replace(c, original=bad)))

    def test_same_work_in_two_intentionally_separate_orders(self):
        s, c = self.x
        a = seal(SCOPE, (s,), (c,))
        b = seal(b"p" * 32, (s,), (c,))
        self.assertNotEqual(a, b)

    def test_reordering_complete_files_requires_new_pin(self):
        s, c = fixture("multi", {"A": "expired", "B": "expired"})
        flipped = replace(c.errors, data=b"\n".join(reversed(c.errors.data.splitlines())))
        pin = seal(SCOPE, (s,), (c,))
        self.assertEqual(combine((s, c)), combine((s, replace(c, errors=flipped))))
        with self.assertRaises(Hold):
            review(SCOPE, (s,), (replace(c, errors=flipped),), pinned=pin)

    def test_local_review_once(self):
        # Claim a review, never a model call. Never use the receipt-set digest as
        # the job key. A different snapshot must not create an independent job.
        _, item = combine(self.x)
        self.assertEqual(item.state, "review_expiry")
        key = b"review\0" + item.custom_id.encode()
        data = seal(SCOPE, (self.x[0],), (self.x[1],)).encode()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "jobs.sqlite"
            identity = HandoffJournal.create(path)

            def attempt(_):
                journal = HandoffJournal(path, identity)
                journal.admit(SCOPE, key, data)
                try:
                    journal.start(SCOPE, key, data)
                except Busy:
                    return 0
                return 1

            with ThreadPoolExecutor(max_workers=8) as pool:
                self.assertEqual(sum(pool.map(attempt, range(32))), 1)
            self.assertEqual(attempt(32), 0)
            later = HandoffJournal(path, identity)
            self.assertEqual(later.admit(SCOPE, key, self.pin.encode())["state"], "request_conflict")


if __name__ == "__main__":
    unittest.main()
