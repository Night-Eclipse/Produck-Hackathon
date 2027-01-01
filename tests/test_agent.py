"""Routing is advisory. Corrections can affect focus but never evidence."""
import json
import unittest
from unittest.mock import patch

import agent
import agent_eval
from judge import same_predictions
import mcp_stdio
import server


def review(query, text='The plan costs $15 each month. Cancellation is allowed in settings.'):
    result, _ = server.run_search(server.validate_request(dict(query=query, mode='local', documents=[text])))
    return result


class LearnedRouting(unittest.TestCase):
    def setUp(self):
        self.coach = agent.Coaches()
        self.owner = ('alice','active')

    def test_unseen_replay_and_inventory(self):
        folder = agent.ROOT/'benchmarks/results/agent'
        saved = json.loads((folder/'final.json').read_text())
        self.assertEqual(json.loads((folder/'final-freeze.json').read_text()),saved['source_sha256'])
        actual = agent_eval.evaluate(final=True)
        self.assertTrue(same_predictions(actual, saved))
        self.assertEqual(actual['count'],70)
        self.assertEqual(actual['inappropriate_inspections'],0)
        self.assertEqual(actual['inspections'],actual['exact'])
        self.assertTrue(all(r['calls']==0 and r['wire_bytes']<=10000 for r in actual['rows']))

    def test_replay_checks_predictions_and_budget_independently_of_elapsed_digits(self):
        row = dict(id='q01', wire_bytes=2018, action='inspect', calls=0, exact=True)
        archived = dict(rows=[row], count=1, joint=1)
        observed = dict(archived, rows=[dict(row, wire_bytes=2020)])
        self.assertTrue(same_predictions(observed, archived))
        for drift in (dict(action='request'), dict(exact=False), dict(calls=1),
                      dict(wire_bytes=10001), dict(wire_bytes=None), dict(wire_bytes=0)):
            self.assertFalse(same_predictions(dict(archived, rows=[dict(row, **drift)]), archived))
        self.assertFalse(same_predictions(dict(observed, joint=0), archived))

    def test_visible_sets(self):
        for audit in (False,True):
            report=agent_eval.evaluate(audit)
            self.assertEqual(report['joint'],report['count'])

    def test_unknown_abstains(self):
        step=self.coach.suggest(self.owner,review('Tell me the weather forecast'))
        self.assertEqual(step['action'],'clarify')

    def test_span_uses_unicode_code_points(self):
        response = review('How do I cancel?', '☀️ Café costs $14 monthly. Cancel your plan in Settings.')
        step = self.coach.suggest(self.owner,response)
        self.assertEqual(step['action'],'inspect')
        e = next(i for i in response['evidence'] if i['id']==step['evidence_id'])
        self.assertEqual(e['passage'][step['start']-e['start']:step['end']-e['start']],
                         'Cancel your plan in Settings.')

    def test_operator_may_not_cancel_for_customer(self):
        step=self.coach.suggest(self.owner,review('Can I cancel?', 'We may discontinue the service at any time.'))
        self.assertEqual(step['action'],'request')

    def test_conflict_survives_feedback(self):
        d,_=server.run_search(server.validate_request(dict(mode='fixture',scenario='dispute',query='Which monthly price applies?')))
        self.assertEqual(self.coach.suggest(self.owner,d)['action'],'compare')
        step=self.coach.teach(self.owner,dict(request_id=d['request_id'],topic='refund'))
        self.assertEqual(step['action'],'compare')

    def test_missing_info_cannot_be_taught_into_existence(self):
        d=review('What is the monthly price?')
        before=json.dumps(d,sort_keys=True)
        self.coach.suggest(self.owner,d)
        with patch.object(server.providers,'research_search') as network:
            step=self.coach.teach(self.owner,dict(request_id=d['request_id'],topic='refund'))
        self.assertEqual(step['action'],'request')
        self.assertNotIn('evidence_id',step)
        self.assertEqual(json.dumps(d,sort_keys=True),before)
        network.assert_not_called()

    def test_near_neighbor_and_reset(self):
        d=review('What is the recurring monthly price for Spruce Premium?')
        self.coach.suggest(self.owner,d)
        self.coach.teach(self.owner,dict(request_id=d['request_id'],topic='cancel'))
        similar=review('Please check the recurring monthly price for Spruce Premium'.replace('Please check','Check'))
        learned=self.coach.suggest(self.owner,similar)
        self.assertEqual(learned['source'],'feedback')
        self.assertEqual(learned['topic'],'cancel')
        self.assertEqual(self.coach.suggest(('bob','active'),d)['source'],'mlp')
        self.assertEqual(self.coach.suggest(('alice','other'),d)['source'],'mlp')
        self.assertEqual(self.coach.teach(self.owner,dict(request_id=d['request_id'],topic='reset'))['lessons'],0)
        self.assertEqual(self.coach.suggest(self.owner,d)['source'],'mlp')

    def test_examples_expire(self):
        with patch('agent.time.monotonic', return_value=10):
            d=review('What is the subscription price?')
            self.coach.suggest(self.owner,d)
        with patch('agent.time.monotonic', return_value=1810):
            with self.assertRaises(ValueError):
                self.coach.teach(self.owner,dict(request_id=d['request_id'],topic='fees'))

    def test_max_examples_and_recent_contexts(self):
        for n in range(40):
            d=review('Which monthly price for tier '+str(n)+'?')
            self.coach.suggest(self.owner,d)
            step=self.coach.teach(self.owner,dict(request_id=d['request_id'],topic='cancel'))
            if n==0:
                old=d['request_id']
        self.assertEqual(step['lessons'],32)
        self.assertNotIn('Which monthly price',repr(self.coach.users))
        with self.assertRaises(ValueError):
            self.coach.teach(self.owner,dict(request_id=old, topic='fees'))

    def test_bad_feedback(self):
        for body in ({},None,dict(request_id='bad',topic='approve'),dict(request_id='bad',topic='fees',query='x')):
            with self.assertRaises(ValueError):
                self.coach.teach(self.owner,body)

    def test_expensive_advice_omitted_before_evidence(self):
        d=review('What is the monthly price?')
        self.assertTrue(d['evidence'])
        d['next_step']={'question':'x'*10000}
        server.compact_search_response(d)
        self.assertNotIn('next_step',d)
        self.assertTrue(d['evidence'])

    def test_mcp_exposes_suggestion_and_exact_quote(self):
        a=mcp_stdio.Adapter()
        self.addCleanup(a.close)
        status,d=a.call('search',dict(query='Can I cancel?',mode='local',documents=['Café. You may cancel in Settings.']))
        self.assertEqual(status,200)
        step=d['next_step']
        self.assertEqual(step['action'],'inspect')
        ev=next(e for e in d['evidence'] if e['id']==step['evidence_id'])
        quote=ev['passage'][step['start']-ev['start']:step['end']-ev['start']]
        status,checked=a.call('citation',dict(evidence_id=ev['id'],quote=quote,start=step['start'],end=step['end']))
        self.assertEqual(checked['quotation'],'exact')
