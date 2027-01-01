"""Tests for the deterministic offline Studio stress benchmark."""
import unittest

import studio_stress


class StudioStressTests(unittest.TestCase):
    def test_small_run_covers_integrity_retrieval_and_outcomes(self):
        report = studio_stress.run_benchmark(8)
        self.assertEqual(report['case_count'], 8)
        self.assertFalse(report['network_used'])
        self.assertEqual(report['retrieval']['cases'], 8)
        self.assertEqual(report['retrieval']['local_provider_calls'], 0)
        self.assertGreater(report['integrity']['exact_citations'], 0)
        self.assertEqual(report['integrity']['evidence'], report['integrity']['exact_citations'])
        self.assertEqual(report['integrity']['tamper_rejections'], report['integrity']['evidence'])
        self.assertEqual(report['integrity']['valid_bundles'], 8)
        self.assertEqual(report['integrity']['invalid_bundle_rejections'], 8)
        self.assertEqual(report['validation']['matches'], report['validation']['checks'])
        self.assertEqual(report['outcome']['expected_calculation_cases'], 2)
        self.assertEqual(report['outcome']['expected_suppression_cases'], 6)
        self.assertEqual(report['outcome']['price_checks'], 2)
        self.assertEqual(report['outcome']['outcome_matches'] +
                         len(report['outcome']['outcome_mismatches']), 8)

    def test_unicode_offsets_and_limit_budgets_are_checked(self):
        report = studio_stress.run_benchmark(16)
        self.assertGreater(report['retrieval']['unicode_offset_checks'], 0)
        self.assertEqual(report['retrieval']['limit_checks'], report['case_count'])
        self.assertGreater(report['outcome']['expected_calculation_cases'], 0)
        self.assertGreater(report['outcome']['expected_suppression_cases'], 0)
        self.assertEqual(report['outcome']['price_checks'], report['outcome']['expected_calculation_cases'])

    def test_invalid_case_count_is_rejected(self):
        for value in (0, 3, True, 4.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                studio_stress.run_benchmark(value)

    def test_extra_nonclipped_passage_does_not_fail_case_24(self):
        report = studio_stress.run_benchmark(25)
        self.assertNotIn(24, {row['case'] for row in report['outcome']['outcome_mismatches']})


if __name__ == '__main__':
    unittest.main()
