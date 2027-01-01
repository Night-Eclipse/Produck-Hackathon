import unittest

import engine
import research


class PolicyCoverage(unittest.TestCase):
    def analyze(self, text, query='Cloud plan monthly price and cancellation', limit=5):
        sources = [dict(text=text, title='Cloud plan', url='https://cloud.example/plan', role='primary')]
        req = dict(query=query, workflow='research', max_results=limit)
        response, snapshots = engine.search(req, sources)
        review = research.analyze(req, sources, response, snapshots)
        for row in review['coverage']:
            if row['evidence_id']:
                self.assertTrue(any((f['evidence_id'], f['start']) == (row['evidence_id'], row['start'])
                                    for f in review['findings']))
        return review

    def test_out_of_window_condition_blocks_estimate(self):
        review = self.analyze('Cloud plan costs $21 monthly with a 12-month commitment.\n\n'
                              'A waiver applies if service fails.', limit=1)
        self.assertNotIn('calculation', review)

    def test_prefix_and_suffix_rates_conflict(self):
        result = self.analyze('Cloud plan costs $21 monthly. The monthly price is $35.')
        self.assertEqual(result['state'], 'conflict')
        self.assertNotIn('calculation', result)

    def test_unanswered_refund(self):
        result = self.analyze('Cloud plan costs $21 monthly.', 'What is the Cloud plan refund policy?')
        self.assertEqual(result['state'], 'insufficient')
        self.assertIsNone(next(r for r in result['coverage'] if r['label'] == 'Refund')['evidence_id'])

    def test_long_navigation_cannot_hide_complete_condition(self):
        text = '# ' + '[Cloud plan price and cancellation](url) ' * 11 + '\n\nCloud plan cancellation is subject to a fee.'
        result = self.analyze(text, limit=1)
        self.assertTrue(any('subject to a fee' in row['quote'] for row in result['findings']))

    def test_numeric_changes_preserved(self):
        text = 'Cloud plan costs $20 monthly.\n\nCloud plan costs $20 monthly.\n\nCloud plan costs $31 monthly.'
        self.assertEqual(self.analyze(text, limit=2)['state'], 'conflict')
