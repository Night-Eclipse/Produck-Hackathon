import unittest

import engine
import research
import server


class FinalReview(unittest.TestCase):
    def review(self, query, body, limit=5):
        request = server.validate_request(dict(workflow='research', mode='fixture',
                                               query=query, max_results=limit))
        sources = [dict(url='https://plan.example/terms', text=body, title='Cloud terms')]
        response, snapshots = engine.search(request, sources)
        return research.analyze(request, sources, response, snapshots)

    def test_hidden_price_and_variable_units_block_total(self):
        for suffix in ['The price later changes to $39 monthly.', 'Each seat is billed separately.',
                       'An additional charge may apply.']:
            result = self.review('Cloud monthly price and commitment',
                                 'Cloud costs $20 monthly with a 12-month commitment.\n\n' + suffix, 1)
            self.assertNotIn('calculation', result)

    def test_annual_price_conflict(self):
        result = self.review('Which Cloud annual price applies?',
                             'Cloud costs $24 per year. Cloud now costs $49 annually.')
        self.assertEqual(result['state'], 'conflict')

    def test_topic_diversity(self):
        result = self.review('Cloud monthly price and refund policy',
                             'The Cloud monthly price is $39 monthly.\n\n'
                             'The March monthly rate is $39 monthly per seat plus fees.\n\n'
                             'Refunds require a receipt.', 2)
        self.assertTrue(any('Refunds require' in f['quote'] for f in result['findings']))

    def test_optional_trace_detail_compaction_preserves_result(self):
        result, _ = server.run_search(server.validate_request(
            dict(query='Cloud Acme monthly price commitment', mode='fixture', scenario='commitment')))
        result['trace'][0]['detail'] = 'x' * 10001
        server.compact_search_response(result)
        self.assertTrue(result['trace_compacted'])
        self.assertEqual(result['review']['calculation']['minimum'], '$180.00')
        self.assertLessEqual(len(server.json_bytes(result)), 10000)

    def test_price_and_term_must_be_linked(self):
        for body in ['Cloud costs $15 monthly; unrelated offer is a 12-month binding commitment.',
                     'Cloud costs $15 monthly with a 12-month term plus $5 monthly.',
                     'Cloud costs $15 monthly with a 12-month term. The monthly rate is $25.',
                     'Cloud costs $15 monthly with a 12-month term. Renewal costs $1,200 monthly.']:
            with self.subTest(body=body):
                self.assertNotIn('calculation', self.review('Cloud monthly price and term', body, 1))

    def test_nonrefundable_annual_payment_stays_visible(self):
        result = self.review('Cloud annual price and cancellation',
                             'Cloud costs $204 per year. Cancellation does not refund the current annual payment.')
        self.assertEqual(result['state'], 'review_required')
        self.assertNotIn('calculation', result)

    def test_archived_trial_display_matches_receipts(self):
        import trial_cards
        self.assertIn(trial_cards.render(), (trial_cards.ROOT / 'static/index.html').read_text())

    def test_policy_regressions_preserve_labels_and_disclose_misses(self):
        import policy_eval
        import json
        for split in ('sealed', 'fresh'):
            result = policy_eval.evaluate(split + '.jsonl')
            saved = json.loads((policy_eval.ROOT / f'benchmarks/results/final/{split}-repeat.json').read_text())
            self.assertEqual(result['input_sha256'], saved['input_sha256'])
            self.assertEqual(result['rows'], saved['rows'])
            self.assertEqual(result['findings'], result['exact'])
            self.assertGreater(result['findings'], 0)
