"""Offline regressions for the forensic review and evidence exports."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from benchmarks import run
import check_bundle
import engine
import providers
import server
import verify
from test_providers import Opener, Response, replies, rpc

ROOT = Path(__file__).resolve().parents[1]


class RevisionTests(unittest.TestCase):
    def test_event_stream_returns_before_eof(self):
        response = Mock(headers={'Content-Type':'text/event-stream'})
        response.readline.side_effect = [
            b': keepalive\r\n', b'\r\n', b'data: {"jsonrpc":"2.0","id":true,"result":{}}\n', b'\n',
            b'data: {"jsonrpc":"2.0",\r\n', b'data: "id":1,"result":{"ok":true}}\r\n', b'\r\n',
            AssertionError('stream would stay open')]
        self.assertTrue(providers.read_rpc_response(response, 1, time.monotonic()+1)['result']['ok'])
        response.read.assert_not_called()

    def test_wrong_rpc_id_and_deadline(self):
        for obj in (rpc(True, {}), rpc(2, {}), dict(id=1, result={})):
            with self.assertRaises(providers._Failure):
                providers.read_rpc_response(Response(obj), 1, time.monotonic()+1)
        with self.assertRaises(providers._Failure):
            providers.read_rpc_response(Response(rpc(1, {})), 1, time.monotonic()-1)

    def test_missing_body_does_not_erase_access_failure(self):
        data = [{'status':200, 'data':{'results':[dict(url='https://example.org/a', access_status='blocked')]}}]
        with patch.dict(os.environ, {'PRODUCK_API_KEY':'fake'}, clear=True), \
                patch.object(providers, 'reserve_call', return_value=True), \
                patch.object(providers.urllib.request, 'build_opener', return_value=Opener(replies(data))):
            docs, errors, _, _ = providers.live_search({'query':'battery'})
        self.assertFalse(errors)
        result, _ = engine.search({'query':'battery'}, docs)
        self.assertIn('blocked', result['failures'][0]['reason'])

    def test_qualification_preserves_controls_and_signals_failure(self):
        for daily, code in [('0', 2), ('1', 1)]:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'receipt.json'
                env = dict(PRODUCK_API_KEY='dummy', PROOFSEARCH_DAILY_CALL_LIMIT=daily,
                           PROOFSEARCH_REQUEST_CALL_LIMIT='1')
                with patch.dict(os.environ, env, clear=True), patch.object(sys, 'path', list(sys.path)), \
                        patch.object(sys, 'argv', ['qualify_live.py','--output',str(path)]), \
                        patch.object(providers.urllib.request, 'build_opener', return_value=Opener([])) as opener, \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        runpy.run_path(str(ROOT / 'qualify_live.py'))
                    self.assertEqual(caught.exception.code, code)
                    if daily == '0':
                        opener.assert_not_called()
                    else:
                        self.assertEqual(json.loads(path.read_text())['provider_attempt_budget'], 1)

    def test_worker_start_failure_releases_permit(self):
        handler = Mock()
        slots = threading.BoundedSemaphore(1)
        token = '9'*64
        with patch.object(server, 'search_slots', slots), patch.object(threading.Thread, 'start', side_effect=RuntimeError):
            server.Handler.handle_search(handler, dict(timeout_ms=1000, cancellation_token=token))
            self.assertEqual(handler.error_json.call_args.args[0], 503)
            self.assertNotIn((handler.cancellation_owner(), token), server.active_searches)
            self.assertTrue(slots.acquire(blocking=False))

    def test_cancel_while_waiting(self):
        handler = Mock()
        handler.session.return_value = 'fixture'
        token = 'a'*64
        key = handler.cancellation_owner(), token
        def finish(timeout):
            server.active_searches[key].set()
            return {'status':'ok'}, {}
        with patch.object(server.queue, 'Queue') as queues, patch.object(threading.Thread, 'start'), \
                patch.object(server, 'search_slots', threading.BoundedSemaphore(1)), \
                patch.object(server, 'store'), patch.dict(server.active_searches, {}):
            queues.return_value.get.side_effect = finish
            server.Handler.handle_search(handler, dict(timeout_ms=1000, cancellation_token=token, mode='fixture', query='x'))
            self.assertEqual(handler.send_json.call_args.args[1]['failures'][0]['reason'], 'Search cancelled')

    def test_failure_survives_query_compaction(self):
        result = server.failure_response(dict(query='\1'*2000, mode='fixture'), 'outage')
        server.compact_search_response(result)
        self.assertEqual(result['failures'][0]['reason'], 'outage')
        self.assertLessEqual(len(server.json_bytes(result)), 10000)

    def test_partial_and_cutoff_contract(self):
        doc = dict(url='https://example.org/a', text='Battery runtime is 8 hours.', access_status='partial',
                   published_at='Tue, 11 Mar 2025 17:00:00 GMT')
        query = dict(query='battery runtime', published_after='2025-03-10')
        result, snapshots = engine.search(query, [doc])
        self.assertEqual(result['status'], 'partial')
        case = dict(request=query, sources=[doc], gold=['8 hours'])
        row = run.evaluate_case(case, result, snapshots, latency_ms=1)
        self.assertFalse(row['blocked_source_leaked'])
        self.assertEqual(row['published_after_checks'], [True])
        query['published_after'] = '2025-03-11'
        row = run.evaluate_case(case, result, snapshots, latency_ms=1)
        self.assertEqual(row['published_after_checks'], [False])
        self.assertFalse(engine.search(query, [doc])[0]['evidence'])

    def test_local_truncation_is_partial(self):
        result, _ = engine.search({'query':'battery'}, [dict(url='https://example.org/a',
                                  text='Battery runtime is eight hours. ' + 'ordinary text. '*7200)])
        self.assertEqual(result['status'], 'partial')
        self.assertTrue(result['evidence'][0]['truncated'])

    def test_error_counts_against_recall(self):
        result, snapshots = server.run_search(server.validate_request(dict(query='Aurora battery',mode='fixture')))
        row = run.evaluate_case({'gold':['8 hours']}, result, snapshots, latency_ms=1)
        failed = dict(row, error='timeout', first_gold_rank=None, all_gold_hit=False)
        self.assertEqual(run._aggregate_metrics([row, failed])['recall_at_5'], .5)
        comparison = run._compute_context_comparison({'cases':[row]}, {'cases':[]})
        self.assertEqual(comparison['gold_cases'], 1)

    def test_empty_benchmark_fails(self):
        self.assertFalse(verify.accept_benchmark(dict(negative_tests={}, splits={})))

    def test_bundle_unicode_and_damage(self):
        result, snapshots = engine.search({'query':'battery'}, [dict(url='https://example.org/a',
                                          text='🔋 Battery lasts 8 hours.')])
        ev = result['evidence'][0]
        bundle = dict(format='proofsearch-evidence-v1', records=[dict(evidence=ev, snapshot=snapshots[ev['id']])])
        self.assertEqual(check_bundle.verify(bundle), 1)
        self.assertEqual(next(check_bundle.locate(bundle, 'Battery'))['start'], 2)
        self.assertFalse(list(check_bundle.locate(bundle, '12 hours')))
        for field in ('snapshot_digest','passage','id','url'):
            with patch.dict(ev, {field:'modified'}), self.assertRaises(ValueError):
                check_bundle.verify(bundle)
