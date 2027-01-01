"""The visible Studio suites are regression gates, including negative controls."""
import json
import unittest

import showcase_eval
import studio_matrix
import studio_stress
import server


class ReleaseTests(unittest.TestCase):
    def test_regression_sets(self):
        for fresh, name in ((False, 'blind'), (True, 'fresh')):
            with self.subTest(name=name):
                r = showcase_eval.evaluate(showcase_eval.ROOT, studio=not fresh, fresh=fresh)
                original = json.loads((showcase_eval.ROOT / 'benchmarks/results/studio' /
                                       (name + '-first.json')).read_text())
                self.assertEqual(r['input_sha256'], original['input_sha256'])
                self.assertEqual(r['states'], r['cases'])
                self.assertEqual(r['calculations'], r['cases'])
                self.assertEqual(r['missed'], 0)
                self.assertGreater(r['findings'], 0)
                self.assertEqual(r['exact'], r['findings'])
                self.assertTrue(all(row['wire_bytes'] <= 10000 for row in r['rows']))

    def test_matrix(self):
        report = studio_matrix.run()
        self.assertEqual(report['totals']['cases'], 1600)
        self.assertTrue(report['passed'], report['failed_indices'][:10])

    def test_stress(self):
        r = studio_stress.run_benchmark()
        self.assertEqual(r['outcome']['outcome_matches'], 240)
        self.assertEqual(r['integrity']['invalid_bundle_rejections'], 240)
        self.assertEqual(r['integrity']['valid_bundles'], 240)
        self.assertEqual(r['integrity']['exact_citations'], r['integrity']['evidence'])
        self.assertEqual(r['integrity']['tamper_rejections'], r['integrity']['evidence'])
        self.assertEqual(r['retrieval']['limit_checks'], 240)
        self.assertEqual(r['validation']['matches'], 11)

    def test_rate_must_be_bound_to_same_offer(self):
        request = server.validate_request(dict(query='What is the monthly price and commitment?',
            mode='local', workflow='research', documents=['Our service costs $19 per month for 12 months.',
            'The rate is fixed for the full term of a different plan.']))
        result, _ = server.run_search(request)
        self.assertNotIn('calculation', result['review'])

    def test_operator_shutdown_does_not_resolve_user_cancellation(self):
        import research
        provider = dict(quote='We reserve the right to modify or discontinue the service.',
                        evidence_id='provider', start=0)
        customer = dict(quote='You may cancel on the billing page.', evidence_id='user', start=0)
        def cancellation(records):
            rows = research.coverage('Can I cancel?', records)
            return next(row['evidence_id'] for row in rows if row['label']=='Cancellation')
        self.assertIsNone(cancellation([provider]))
        self.assertEqual(cancellation([provider,customer]), 'user')
