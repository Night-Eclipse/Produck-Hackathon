"""Offline integration checks for the opt-in research workflow."""
import unittest
from unittest.mock import patch

import server


class ResearchRequestTests(unittest.TestCase):
    def research_request(self, scenario='commitment', **extra):
        request = {
            'query': 'Acme Pro monthly price commitment cancellation terms',
            'mode': 'fixture',
            'workflow': 'research',
            'scenario': scenario,
        }
        request.update(extra)
        return request

    def test_research_workflow_accepts_scenarios_and_respects_budgets(self):
        for scenario in ('commitment', 'dispute', 'missing_terms'):
            with self.subTest(scenario=scenario):
                request = server.validate_request(self.research_request(
                    scenario, max_results=10, max_output_chars=12000))
                self.assertEqual(request['workflow'], 'research')
                self.assertEqual(request['scenario'], scenario)
                self.assertEqual(request['max_results'], 5)
                self.assertEqual(request['max_output_chars'], 3000)

    def test_live_research_requires_exactly_one_included_domain(self):
        base = self.research_request(mode='live')
        for domains in ([], ['docs.python.org', 'python.org']):
            with self.subTest(domains=domains), self.assertRaises(ValueError):
                server.validate_request({**base, 'include_domains': domains})
        request = server.validate_request({**base, 'include_domains': ['docs.python.org']})
        self.assertEqual(request['include_domains'], ['docs.python.org'])

    def test_research_workflow_and_scenario_are_validated(self):
        for update in ({'workflow': 'unknown'}, {'scenario': 'not-a-scenario'}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                server.validate_request(self.research_request(**update))


class ResearchRunTests(unittest.TestCase):
    def research_request(self, scenario='commitment', **extra):
        request = {
            'query': 'Acme Pro monthly price commitment cancellation terms',
            'mode': 'fixture',
            'workflow': 'research',
            'scenario': scenario,
        }
        request.update(extra)
        return request

    def test_fixture_scenarios_return_trace_and_review_with_grounded_spans(self):
        expected_states = {
            'commitment': 'review_required',
            'dispute': 'conflict',
            'missing_terms': 'insufficient',
        }
        for scenario in ('commitment', 'dispute', 'missing_terms'):
            with self.subTest(scenario=scenario):
                request = server.validate_request(self.research_request(scenario))
                response, snapshots = server.run_search(request)
                self.assertIn(response['status'], ('ok', 'partial', 'no_evidence', 'failed'))
                trace = response['trace']
                self.assertIsInstance(trace, list)
                for step in trace:
                    self.assertTrue({'phase', 'provider', 'status', 'elapsed_ms', 'detail'} <= set(step))
                    self.assertEqual(step['elapsed_ms'], 0)
                review = response['review']
                self.assertTrue({'state', 'summary', 'findings'} <= set(review))
                self.assertIsInstance(review['summary'], str)
                self.assertIsInstance(review['findings'], list)
                self.assertEqual(review['state'], expected_states[scenario])
                self.assertTrue(review['findings'])
                for finding in review['findings']:
                    self.assertTrue({'evidence_id', 'quote', 'start', 'end'} <= set(finding))
                    self.assertIn(finding['evidence_id'], snapshots)
                    self.assertIsInstance(finding['start'], int)
                    self.assertIsInstance(finding['end'], int)
                    self.assertGreaterEqual(finding['start'], 0)
                    self.assertGreater(finding['end'], finding['start'])
                    self.assertEqual(
                        snapshots[finding['evidence_id']][finding['start']:finding['end']],
                        finding['quote'],
                    )

    def test_live_research_uses_research_provider_and_passes_call_budget(self):
        request = server.validate_request(self.research_request(
            mode='live', include_domains=['docs.python.org'], max_results=2))
        supplied = ([{
            'url': 'https://docs.python.org/3/library/unittest.html',
            'title': 'Acme Pro pricing',
            'text': 'Acme Pro costs $15 monthly under the current plan.',
            'provider': 'fixture-provider', 'retrieval_mode': 'fixture',
            'access_status': 'ok',
        }], [], 1, [], [{
            'phase': 'search', 'provider': 'test-provider', 'status': 'ok',
            'elapsed_ms': 0, 'detail': 'mocked',
        }])
        with patch.object(server.providers, 'research_search', return_value=supplied) as search:
            response, snapshots = server.run_search(request)
        search.assert_called_once_with(request)
        self.assertEqual(response['trace'], supplied[-1])
        self.assertEqual(response['usage']['calls'], 1)
        self.assertTrue(snapshots)


class ResearchCompactionTests(unittest.TestCase):
    def test_compaction_invalidates_review_when_cited_evidence_is_omitted(self):
        evidence = [
            {'id': 'ev{}'.format(i), 'passage': 'evidence {}'.format(i)}
            for i in range(6)
        ]
        response = {
            'request_id': 'research-test', 'mode': 'fixture', 'query': 'q',
            'status': 'ok', 'evidence': evidence, 'failures': [], 'warnings': [],
            'usage': {'elapsed_ms': 0, 'calls': 0, 'output_chars': 0,
                      'input_chars': 0, 'cost_usd': None},
            'trace': [],
            'review': {'state': 'supported', 'summary': 'Six source findings.',
                       'findings': [
                           {'evidence_id': item['id'], 'quote': item['passage'],
                            'start': 0, 'end': len(item['passage'])}
                           for item in evidence
                       ]},
        }
        compacted = server.compact_search_response(response)
        self.assertTrue(compacted.get('response_truncated'))
        self.assertEqual(len(compacted['evidence']), 5)
        self.assertEqual(compacted['review']['state'], 'insufficient')
        self.assertEqual(compacted['review']['findings'], [])
        self.assertLessEqual(len(server.json_bytes(compacted)), server.MAX_SEARCH_BYTES)


if __name__ == '__main__':
    unittest.main()
