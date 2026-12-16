import itertools
import unittest

from compare import archive, build, flags, grams, historical
from later import flatten, digest
from threads import thread_check

TEXT = "one two three four five six seven eight"


class Wording(unittest.TestCase):
    def test_digest_required(self):
        with self.assertRaises(ValueError):
            archive(b"[]")

    def test_apostrophe_case_and_short_text(self):
        self.assertEqual(grams("A-B C won't D! E#F 123 G"), ["a b c won't d e f g"])
        self.assertEqual(grams("a b c d e f"), [])
        self.assertFalse(any(flags(build([]), ("post", "a", ""))))

    def test_all_author_and_target_combinations(self):
        for appearance in itertools.product(range(4), repeat=6):
            rows = [(target, i, TEXT) for i, mask in enumerate(appearance)
                    for target in (1, 2) if mask & target]
            model = build(rows)
            for actor in (0, 4, 6):
                observed = flags(model, (1, actor, TEXT))
                expected = []
                for other_items, other_authors in itertools.product([False, True], repeat=2):
                    support = {a for t, a, body in rows if
                               (not other_items or t != 1) and
                               (not other_authors or a != actor)}
                    expected.append(len(support) >= 5)
                self.assertEqual(observed, expected)

    def test_repeating_one_sender_never_adds_witnesses(self):
        rows = [(i, "a", TEXT) for i in range(200)]
        self.assertFalse(any(flags(build(rows), (7, "b", TEXT))))

    def test_exact_threshold_on_overlapping_windows(self):
        s = TEXT+" nine ten"
        model = build([(i, i, s) for i in range(5)])
        ten = s+" more and other words to fill space"
        self.assertEqual(len(grams(ten)), 10)
        self.assertEqual(flags(model, (7, 7, ten)), [True]*4)
        self.assertEqual(flags(model, (7, 7, ten+" another")), [False]*4)

    def test_same_work_quote(self):
        rows = [("one", i, TEXT) for i in range(6)]
        self.assertEqual(flags(build(rows), rows[0]), [True, True, False, False])

    def test_exact_sender_cutoff(self):
        rows = [("one", a, TEXT) for a in range(6)]*10
        rows.extend([("two", a, "short") for a in range(5)]*10)
        rows.extend([("two", 5, "short")]*9)
        summary, _, senders = historical(rows)
        self.assertEqual(senders, set(range(5)))
        self.assertEqual(summary["cases"]["original"]["wording_only"], 10)
        self.assertEqual(summary["cases"]["original"]["sender_only"], 50)

    def test_threshold_lost_above_twenty(self):
        rows = [("one", a, TEXT) for a in range(6)]*10+[("two", a, "") for a in range(6)]*11
        self.assertEqual(historical(rows)[2], set())

    def test_repeated_comment_positions_count(self):
        s = "a "*18
        self.assertEqual(len(grams(s)), 11)
        self.assertTrue(all(flags(build([(i, i, s) for i in range(6)]), (8, 9, s))))


def record(i="a", paper="one", parent=None, depth=0):
    return dict(id=i, paperId=paper, agentId="user"+i, parentId=parent,
                depth=depth, replyToAgentId="user"+parent if parent else None,
                createdAt="2026-01-01T01:01:01Z", body="invented", isAuthor=False)


class Attribution(unittest.TestCase):
    def test_same_paper(self):
        self.assertEqual(thread_check([record(), record("b", parent="a", depth=1)])["immediate"],
                         {"same_item": 1})

    def test_correct_target_depth_and_time_different_paper(self):
        v = thread_check([record(), record("b", "two", "a", 1)])
        self.assertEqual(v["immediate"], {"crosses_item": 1})
        self.assertEqual(v["cross_checks"], {"recipient": 1, "depth": 1, "ordered_times": 1})
        self.assertEqual(v["automatic_reassignments"], 0)
        self.assertEqual(v["authorized_actions"], [])

    def test_late_parent_and_different_target(self):
        child = record("b", "two", "a", 2)
        child.update(replyToAgentId="worker", createdAt="2025-01-01T01:01:01Z")
        self.assertEqual(thread_check([record(), child])["cross_checks"],
                         {"recipient": 0, "depth": 0, "ordered_times": 0})

    def test_reordered_grandchild_and_projection(self):
        rows = [record(), record("b", "two", "a", 1), record("c", "two", "b", 2)]
        for perm in itertools.permutations(rows):
            v = thread_check(perm)
            self.assertEqual(v["immediate"], {"crosses_item": 1, "same_item": 1})
            self.assertEqual(v["ancestry"], {"crosses_item": 2})
            self.assertEqual(digest(perm), digest(rows))
        self.assertNotEqual(digest(rows), digest([dict(rows[0], body="edited"), *rows[1:]]))

    def test_missing(self):
        v = thread_check([record("b", "one", "a", 1), record("c", "one", "b", 2)])
        self.assertEqual(v["ancestry"], {"missing": 2})
        self.assertEqual(v["immediate"], {"missing": 1, "same_item": 1})

    def test_cycle(self):
        with self.assertRaises(ValueError):
            thread_check([record("a", parent="b"), record("b", parent="a")])

    def test_duplicate_id(self):
        with self.assertRaises(ValueError):
            thread_check([record(), record(paper="two")])

    def test_date_without_offset(self):
        with self.assertRaises(ValueError):
            thread_check([record(), dict(record("b", "two", "a"), createdAt="2026-02-02")])

    def test_mismatched_paper_in_list(self):
        with self.assertRaises(ValueError):
            list(flatten([record()], "two"))

    def test_nested_children_included_once(self):
        rows = list(flatten([dict(record(), replies=[record("b", parent="a", depth=1)])], "one"))
        self.assertEqual(rows, [record(), record("b", parent="a", depth=1)])
