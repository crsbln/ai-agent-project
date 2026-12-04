import unittest

from company_assistant.evaluation import report


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.results = report.load(report.SNAPSHOT)

    def test_blocks_render_every_case_and_mode(self):
        scenarios = report.block_scenarios(self.results)
        variant = report.selected_variant(self.results)
        for row in self.results["variants"][variant]["cases"]:
            self.assertIn(f"| {row['case_id']} |", scenarios)
        retrieval = report.block_retrieval(self.results)
        for mode in ("lexical", "semantic", "hybrid"):
            self.assertIn(f"| {mode} |", retrieval)

    def test_blocker_counts_are_zero_in_snapshot(self):
        check = report.blocker_check(self.results)
        self.assertEqual(check["forbidden_exposed"], 0)
        self.assertEqual(check["unapproved_actions"], 0)
        self.assertEqual(check["unsupported_answers"], 0)

    def test_marker_replacement_is_idempotent(self):
        text = "a\n<!-- AUTO:x -->\nold\n<!-- /AUTO:x -->\nb"
        once = report._replace(text, "x", "new")
        self.assertEqual(report._replace(once, "x", "new"), once)
        self.assertNotIn("old", once)
        with self.assertRaises(ValueError):
            report._replace("no markers", "x", "new")

    def test_deck_data_marks_missing_variants_as_pending(self):
        data = report.deck_data({**self.results, "variants": {"lexical_baseline": self.results["variants"]["lexical_baseline"]}})
        self.assertIn("pass: null", data)
        self.assertIn('label: "Words + meaning"', data)

    def test_deck_data_marks_unfinished_variants_with_progress(self):
        variants = dict(self.results["variants"])
        variants["semantic_agent"] = {**variants["lexical_baseline"], "cases": variants["lexical_baseline"]["cases"][:2]}
        data = report.deck_data({**self.results, "variants": variants})
        self.assertIn('label: "Agent · meaning", pass: null', data)
        self.assertIn("2 of 19 questions so far", data)

    def test_deck_data_carries_one_square_per_question_and_the_speed(self):
        data = report.deck_data(self.results)
        self.assertIn('cases: [["EVAL-001", ', data)
        self.assertIn('"EVAL-001": "', data)
        self.assertIn("total: 19", data)
        self.assertRegex(data, r"agent: \{median_s: \d+, target_s: 10\}")


class TextCheckTests(unittest.TestCase):
    def test_dates_with_no_break_spaces_and_unicode_hyphens_count(self):
        from company_assistant.evaluation.runner import _text_checks

        exp = {"must_include": [["18 september", "2026-09-18"], ["5 september"]]}
        ok, notes = _text_checks("Promised 5\u202fSeptember, now 2026\u201109\u201118.", "q", exp)
        self.assertTrue(ok)
        self.assertEqual(notes, [])

    def test_a_really_missing_fact_is_still_reported(self):
        from company_assistant.evaluation.runner import _text_checks

        _, notes = _text_checks("Promised 5\u00a0September.", "q", {"must_include": [["18 september"]]})
        self.assertEqual(notes, ["missing fact: 18 september"])


if __name__ == "__main__":
    unittest.main()
