import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proofsearch"))
import providers


class Response:
    def __init__(self, value, headers=None):
        self.raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.headers = headers or {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def readline(self, limit):
        if not hasattr(self, 'stream'):
            self.stream = io.BytesIO(self.raw)
        return self.stream.readline(limit)

    def read(self, limit):
        return self.raw[:limit]


def rpc(ident, result):
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def replies(payload):
    return [Response(rpc(1, {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}), {"Mcp-Session-Id": "session"}),
            Response(b""), Response(rpc(2, {"structuredContent": payload}))]


class Opener:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        return next(self.responses)


class ProviderTests(unittest.TestCase):
    def setUp(self):
        allowance = patch.object(providers, 'reserve_call', return_value=True)
        allowance.start()
        self.addCleanup(allowance.stop)

    def run_search(self, response, request=None):
        opener = Opener(replies(response))
        with patch.dict(os.environ, {"PRODUCK_API_KEY": "test-secret"}), patch.object(providers.urllib.request, "build_opener", return_value=opener):
            result = providers.live_search(request or {"query": "test"})
        return result, opener

    def test_success_and_compiled_request(self):
        data = [{"status": 200, "data": {"results": [
            {"url": "https://example.org/a", "title": "A", "raw_content": "Full text", "content": "summary"},
            {"url": "https://example.org/b", "title": "B", "content": "Snippet"}]}}]
        (sources, failures, calls, warnings), opener = self.run_search(data, {"query": 'x"); evil(); //', "max_results": 10})
        self.assertEqual([s["retrieval_mode"] for s in sources], ["extract", "snippet"])
        self.assertEqual(failures, [])
        self.assertEqual(calls, 1)
        self.assertTrue(warnings)
        sent = json.loads(opener.requests[2][0].data)
        code = sent["params"]["arguments"]["code"]
        prefix = 'async () => { const out=[]; out.push(await produck.call('
        suffix = '));return out; }'
        self.assertTrue(code.startswith(prefix) and code.endswith(suffix))
        call = json.loads(code[len(prefix):-len(suffix)])
        self.assertEqual(call["body"]["query"], 'x"); evil(); //')
        self.assertEqual(call["body"]["max_results"], 3)
        self.assertEqual(call["body"]["search_depth"], "basic")
        self.assertEqual(opener.requests[2][0].full_url, providers._URL)
        self.assertEqual(opener.requests[2][0].get_header("Mcp-session-id"), "session")

    def test_nested_502_and_errors_are_not_results(self):
        for payload in ([{"status": 502, "headers": {"Retry-After": "10"}, "data": {"results": []}}], [{"status": 200, "data": {"error": "test-secret"}}]):
            (sources, failures, calls, _), _ = self.run_search(payload)
            self.assertFalse(sources)
            self.assertEqual(calls, 1)
            self.assertNotIn("test-secret", str(failures))
            self.assertTrue(failures)

    def test_actual_envelope_fallback_and_restrictions(self):
        first = {"result": [{"route_id": "tavily:post:/search", "status": 502,
                             "headers": {}, "body": {}}], "error": None}
        second = {"result": [{"route_id": "exa:post:/search", "status": 200,
                              "headers": {}, "body": {"results": [
                                  {"url": "https://docs.example.org/a", "title": "A", "text": "Full", "retrieved_at": "2026-01-01"},
                                  {"url": "https://docs.example.org/b", "title": "B", "snippet": "Summary"},
                                  {"url": "https://other.org/", "title": "C", "text": "Other"}]}}], "error": None}
        responses = replies(first) + [Response(rpc(3, {"structuredContent": second}))]
        opener = Opener(responses)
        request = {"query": "private query", "include_domains": ["example.org"], "exclude_domains": ["blocked.example.org"]}
        with patch.dict(os.environ, {"PRODUCK_API_KEY": "test-secret"}), patch.object(providers.urllib.request, "build_opener", return_value=opener) as build:
            sources, failures, calls, warnings = providers.live_search(request)
        self.assertEqual(calls, 2)
        self.assertEqual(failures, [])
        self.assertEqual([s["provider"] for s in sources], ["exa", "exa"])
        self.assertEqual([s["retrieval_mode"] for s in sources], ["extract", "snippet"])
        self.assertEqual(sources[0]["retrieved_at"], "2026-01-01")
        self.assertIn("tavily HTTP 502", warnings[0])
        self.assertNotIn("private query", str(warnings))
        self.assertTrue(any(isinstance(h, providers.urllib.request.ProxyHandler) and h.proxies == {} for h in build.call_args.args))
        code = json.loads(opener.requests[3][0].data)["params"]["arguments"]["code"]
        prefix = 'async () => { const out=[]; out.push(await produck.call('
        call = json.loads(code[len(prefix):-len('));return out; }')])
        self.assertEqual(call["route_id"], "exa:post:/search")
        self.assertEqual(call["body"]["numResults"], 3)
        self.assertEqual(call["body"]["contents"], {"text": {"maxCharacters": 8000}})
        self.assertEqual(call["body"]["includeDomains"], ["example.org"])
        self.assertEqual(call["body"]["excludeDomains"], ["blocked.example.org"])

    def test_retry_after_and_non_retryable_status(self):
        for status, headers in ((502, {"retry-after": "1"}), (400, {})):
            payload = {"result": [{"status": status, "headers": headers, "body": {}}], "error": None}
            (sources, failures, calls, warnings), opener = self.run_search(payload, {"query": "sensitive query"})
            self.assertFalse(sources)
            self.assertEqual(calls, 1)
            self.assertEqual(len(opener.requests), 3)
            self.assertIn("tavily HTTP " + str(status), failures[0]["reason"])
            self.assertNotIn("sensitive query", str(failures))
            self.assertFalse(warnings)

    def test_reject_unsafe_urls(self):
        urls = ["http://example.org", "https://127.0.0.1", "https://2130706433", "https://0x7f.0.0.1", "https://localhost", "https://x.local", "https://user:pass@example.org", "https://example.org/ok"]
        results = [{"url": url, "title": "title", "text": "text"} for url in urls]
        for offset in range(0, len(results), 3):
            payload = {"result": [{"status": 200, "headers": {}, "body": {"results": results[offset:offset + 3]}}], "error": None}
            (sources, failures, calls, _), _ = self.run_search(payload)
            self.assertFalse(failures)
            self.assertEqual(calls, 1)
            self.assertTrue(all(s["url"] == "https://example.org/ok" for s in sources))
        self.assertEqual(providers._safe_host("https://example.org/ok"), "example.org")

    def test_outer_http_error_is_distinct(self):
        import urllib.error
        responses = replies([])
        class ErrorOpener(Opener):
            def open(self, request, timeout):
                if len(self.requests) == 2:
                    self.requests.append((request, timeout))
                    raise urllib.error.HTTPError(request.full_url, 502, "bad", {"Retry-After": "1"}, io.BytesIO())
                return super().open(request, timeout)
        opener = ErrorOpener(responses)
        with patch.dict(os.environ, {"PRODUCK_API_KEY": "test-secret"}), patch.object(providers.urllib.request, "build_opener", return_value=opener):
            _, failures, calls, _ = providers.live_search({"query": "private query"})
        self.assertEqual(calls, 1)
        self.assertEqual(failures[0]["reason"], "MCP HTTP 502")

    def test_timeout_fallback_and_call_count(self):
        class TimeoutOpener(Opener):
            def open(self, request, timeout):
                if len(self.requests) == 2:
                    self.requests.append((request, timeout))
                    raise TimeoutError("secret query")
                return super().open(request, timeout)
        responses = replies([])[:2] + [Response(rpc(3, {"structuredContent": {"result": [{"status": 200, "body": {"results": []}}], "error": None}}))]
        opener = TimeoutOpener(responses)
        with patch.dict(os.environ, {"PRODUCK_API_KEY": "test-secret"}), patch.object(providers.urllib.request, "build_opener", return_value=opener):
            sources, failures, calls, warnings = providers.live_search({"query": "secret query"})
        self.assertEqual((sources, failures, calls), ([], [], 2))
        self.assertIn("MCP transport failure", warnings[0])
        self.assertNotIn("secret query", str(warnings))
        self.assertTrue(all(0 < timeout <= 15 for _, timeout in opener.requests))

    def test_malformed_and_result_budget(self):
        for payload in ({"unexpected": "value"}, [{"data": {"results": [{}] * 4}}], [{"data": {"results": [1]}}]):
            (sources, failures, _, _), _ = self.run_search(payload)
            self.assertFalse(sources)
            self.assertTrue(failures)

    def test_missing_key_and_invalid_budget(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(providers.urllib.request, "build_opener") as opener:
            self.assertEqual(providers.live_search({"query": "test"})[2], 0)
            opener.assert_not_called()
        with patch.dict(os.environ, {"PRODUCK_API_KEY": "test-secret"}), patch.object(providers.urllib.request, "build_opener") as opener:
            self.assertTrue(providers.live_search({"query": "test", "timeout_ms": 500000})[1])
            opener.assert_not_called()

    def test_sse_and_text_content(self):
        envelope = rpc(2, {"content": [{"type": "text", "text": json.dumps([{"statusCode": 200, "body": {"results": []}}])}]})
        responses = replies([])
        responses[2] = Response(("event: message\ndata: " + json.dumps(envelope) + "\n\n").encode(), {"Content-Type": "text/event-stream"})
        with patch.dict(os.environ, {"PRODUCK_API_KEY": "test-secret"}), patch.object(providers.urllib.request, "build_opener", return_value=Opener(responses)):
            self.assertEqual(providers.live_search({"query": "test"})[:3], ([], [], 1))

    def test_research_workflow_discovers_search_then_extracts_exact_host(self):
        def tool_reply(ident, route_id, result):
            return Response(rpc(ident, {"structuredContent": {"routeId": route_id, "result": result}}))
        def route_reply(ident, route_id):
            return Response(rpc(ident, {"structuredContent": {"routeId": route_id, "auth_status": "instant"}}))
        responses = [
            Response(rpc(1, {"protocolVersion": providers._VERSION, "capabilities": {"tools": {}}}), {"Mcp-Session-Id": "session"}),
            Response(b""),
            route_reply(2, "tavily:post:/search"),
            tool_reply(3, "tavily:post:/search", {"results": [{"url": "https://docs.example.org/page?q=private", "title": "Page", "content": "short"}]}),
            route_reply(4, "firecrawl:post:/scrape"),
            tool_reply(5, "firecrawl:post:/scrape", {"data": {"markdown": "Full primary text"}}),
        ]
        opener = Opener(responses)
        request = {"query": "test", "include_domains": ["docs.example.org"], "max_pages": 1}
        with patch.dict(os.environ, {"PRODUCK_API_KEY": "test-secret"}), patch.object(providers.urllib.request, "build_opener", return_value=opener), patch.object(providers, "reserve_call", return_value=True):
            sources, failures, calls, warnings, trace = providers.research_search(request)
        self.assertEqual(calls, 2)
        self.assertEqual(failures, [])
        self.assertEqual(sources[0]["role"], "primary")
        self.assertEqual(sources[0]["url"], "https://docs.example.org/page")
        self.assertEqual(sources[1]["role"], "discovery")
        self.assertFalse(any("outside.org" in str(source) for source in sources))
        self.assertLessEqual(len(trace), 5)
        self.assertEqual([item["phase"] for item in trace if item["phase"] in ("search", "extract")], ["search", "extract"])
        search_discovery = json.loads(opener.requests[2][0].data)["params"]
        search_call = json.loads(opener.requests[3][0].data)["params"]["arguments"]["code"]
        extraction_discovery = json.loads(opener.requests[4][0].data)["params"]
        extraction_call = json.loads(opener.requests[5][0].data)["params"]["arguments"]["code"]
        self.assertEqual(search_discovery["name"], "search")
        self.assertIn('produck.getRoute("tavily:post:/search")', search_discovery["arguments"]["code"])
        self.assertEqual(extraction_discovery["name"], "search")
        self.assertIn('produck.getRoute("firecrawl:post:/scrape")', extraction_discovery["arguments"]["code"])
        self.assertIn('"url": "https://docs.example.org/page"', extraction_call)
        self.assertNotIn("?q=private", extraction_call)

    def test_research_requires_exact_safe_domain_and_never_opens_network(self):
        with patch.dict(os.environ, {"PRODUCK_API_KEY": "test-secret"}), patch.object(providers.urllib.request, "build_opener") as build:
            for domain in (["example.org", "other.org"], ["localhost"], ["127.0.0.1"], []):
                sources, failures, calls, warnings, trace = providers.research_search({"query": "test", "include_domains": domain})
                self.assertFalse(sources)
                self.assertTrue(failures)
                self.assertEqual(calls, 0)
                self.assertFalse(trace)
            build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
