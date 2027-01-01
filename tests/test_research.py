import json
import unittest

import engine
import research


class ResearchTests(unittest.TestCase):
    def run_case(self, scenario, query):
        sources = research.fixtures(scenario)
        response, snapshots = engine.search({'query': query, 'max_results': 5}, sources)
        return sources, response, snapshots, research.analyze({'query': query}, sources, response, snapshots)

    def test_commitment_surfaces_price_and_binding_term(self):
        q = 'Acme Pro advertised monthly price commitment cancel early cancellation fee'
        _, response, snapshots, result = self.run_case('commitment', q)
        self.assertEqual(result['state'], 'review_required')
        self.assertEqual({f['kind'] for f in result['findings']} & {'price', 'commitment'}, {'price', 'commitment'})
        self.assertEqual(len(response['evidence']), 2)
        self.assertIn('Early cancellation may require', ' '.join(f['quote'] for f in result['findings']))
        self.assert_all_quotes_exact(result, snapshots)
        self.assertEqual(result['calculation'], {'monthly': '$15', 'months': 12, 'minimum': '$180.00'})

    def test_dispute_is_conflict(self):
        _, _, snapshots, result = self.run_case('dispute', 'Acme Pro monthly price current introductory offer')
        self.assertEqual(result['state'], 'conflict')
        self.assert_all_quotes_exact(result, snapshots)

    def test_missing_terms_abstains(self):
        _, _, snapshots, result = self.run_case('missing_terms', 'Acme cancellation minimum term early cancellation fee')
        self.assertEqual(result['state'], 'insufficient')
        self.assert_all_quotes_exact(result, snapshots)

    def test_bad_offsets_are_not_reported(self):
        sources = research.fixtures('commitment')
        response, snapshots = engine.search({'query': 'Acme monthly commitment'}, sources)
        invalid_id = response['evidence'][0]['id']
        response['evidence'] = [response['evidence'][0]]
        response['evidence'][0]['start'] += 1
        result = research.analyze({'query': 'cancel'}, sources, response, snapshots)
        self.assertEqual(result['state'], 'insufficient')
        self.assertFalse(result['findings'])
        self.assertNotIn(invalid_id, [f['evidence_id'] for f in result['findings']])

    def test_serialized_size_is_bounded(self):
        sources = research.fixtures('commitment')
        response, snapshots = engine.search({'query': 'Acme monthly commitment cancellation'}, sources)
        result = research.analyze({'query': 'cancel'}, sources, response, snapshots)
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode('utf-8')), 1800)

    def assert_all_quotes_exact(self, result, snapshots):
        for f in result['findings']:
            snap = snapshots[f['evidence_id']]
            self.assertEqual(snap[f['start']:f['end']], f['quote'])


if __name__ == '__main__':
    unittest.main()
