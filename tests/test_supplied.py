"""Regression tests for local policy review and provider route selection."""
import json
import unittest
from unittest.mock import patch

import check_bundle
import mcp_stdio
import server


OFFER = 'Studio Pro costs $18 per month with a 12-month commitment.'
TERMS = 'Cancellation requires 30 days of written notice.'
QUESTION = 'What is the monthly price, minimum term and cancellation policy?'


def review(*documents, query=QUESTION, **options):
    request = server.validate_request(dict(mode='local', query=query, documents=list(documents), **options))
    with patch.object(server.providers, 'research_search') as paid, patch.object(server.providers, 'live_search') as search:
        response, snapshots = server.run_search(request)
    paid.assert_not_called()
    search.assert_not_called()
    return server.compact_search_response(response), snapshots


class SuppliedTests(unittest.TestCase):
    def test_documents_never_reach_live_or_fixture(self):
        for mode in ('live', 'fixture'):
            with self.assertRaises(ValueError):
                server.validate_request(dict(mode=mode, query=QUESTION, documents=[OFFER]))

    def test_invalid_or_incomplete_source_set(self):
        for fields in [dict(documents=v) for v in ([], [''], [' '], [None], [OFFER]*3,
                         ['a'*12001], ['🌐'*7000], ['\udfff'])] + [
                             dict(documents=[OFFER], workflow='standard'),
                             dict(documents=[OFFER], include_domains=['example.org']),
                             dict(documents=[OFFER], search_provider='exa'),
                             dict(documents=[OFFER, TERMS], max_results=1)]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                server.validate_request(dict(mode='local', query=QUESTION, **fields))

    def test_complete_documents_with_unicode_check_offline(self):
        response, snapshots = review('🎟️ ' + OFFER, TERMS)
        self.assertEqual(response['usage']['calls'], 0)
        self.assertEqual(response['review']['calculation']['minimum'], '$216.00')
        self.assertEqual(response['status'], 'ok')
        self.assertTrue(all(e['role'] == 'supplied' for e in response['evidence']))
        self.assertEqual(2, check_bundle.verify(dict(format='proofsearch-evidence-v1',
            findings=response['review']['findings'], records=[
                dict(evidence=e, snapshot=snapshots[e['id']]) for e in response['evidence']])))
        self.assertLessEqual(len(server.json_bytes(response)), 10000)

    def test_missing_document_suppresses_total(self):
        response, _ = review(OFFER, 'Apples and oranges.')
        self.assertEqual(response['review']['state'], 'insufficient')
        self.assertNotIn('calculation', response['review'])

    def test_explicit_at_will_release_and_exit_charge(self):
        for phrase in ['You may terminate at any time without penalty.',
                       'You can cancel without an exit charge.']:
            response, _ = review(OFFER, phrase, query=QUESTION + ' Any cancellation fees?')
            result = response['review']
            self.assertNotIn('calculation', result)
            self.assertTrue(next(r for r in result['coverage'] if r['label']=='Fees')['evidence_id'])

    def test_lock_in_vocabulary(self):
        for term in ('The subscriber is locked in for one year.', 'There is a 12-billing-cycle lock-in.'):
            response, _ = review('Studio Pro costs $18 monthly.\n\n' + term)
            self.assertTrue(any(term in f['quote'] for f in response['review']['findings']))
            self.assertTrue(next(r for r in response['review']['coverage'] if r['label']=='Minimum term')['evidence_id'])

    def test_provider_selector_requires_live_research(self):
        for fields in [dict(mode='fixture'), dict(mode='live'), dict(mode='live', workflow='research', search_provider='other')]:
            with self.assertRaises(ValueError):
                server.validate_request(dict(dict(query=QUESTION, include_domains=['docs.example.org'],search_provider='exa'), **fields))

    def test_mcp_review_and_same_process_citation(self):
        adapter = mcp_stdio.Adapter()
        self.addCleanup(adapter.close)
        adapter.dispatch(dict(jsonrpc='2.0', id=1, method='initialize', params={
            'protocolVersion':'2025-06-18', 'capabilities':{}, 'clientInfo':{'name':'judge','version':'1'}}))
        adapter.dispatch(dict(jsonrpc='2.0', method='notifications/initialized'))
        def call(i, tool, args):
            reply = adapter.dispatch(dict(jsonrpc='2.0', id=i, method='tools/call', params=dict(name=tool, arguments=args)))
            self.assertFalse(reply['result']['isError'], reply)
            self.assertLessEqual(len(server.json_bytes(reply))+1, 10000)
            return json.loads(reply['result']['content'][0]['text'])
        result = call(2, 'search', dict(mode='local', documents=[OFFER, TERMS], query=QUESTION))
        self.assertEqual(result['usage']['calls'], 0)
        finding = result['review']['findings'][0]
        verified = call(3, 'citation', {k:finding[k] for k in ('quote','evidence_id','start','end')})
        self.assertEqual(verified['quotation'], 'exact')

    def test_rehearsal_panel_matches_frozen_results(self):
        import trial_cards
        self.assertIn(trial_cards.fault_options(), (trial_cards.ROOT/'static/index.html').read_text())

    def test_visible_showcase_replay(self):
        import showcase_eval
        report = showcase_eval.evaluate(showcase_eval.ROOT)
        recorded = json.loads((showcase_eval.ROOT/'benchmarks/results/showcase/revised.json').read_text())
        # Source revisions change hashes. Retain strict checks on inputs and every outcome.
        self.assertEqual(report['input_sha256'], recorded['input_sha256'])
        self.assertEqual(report['rows'], recorded['rows'])
        self.assertEqual(report['states'], 16)
        self.assertEqual(report['incorrect_totals'], 0)
        self.assertEqual(report['missed'], 0)
