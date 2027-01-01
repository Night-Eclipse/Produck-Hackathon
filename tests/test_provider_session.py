"""Mocked tests for MCP session expiry and Firecrawl completeness."""
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proofsearch"))
import providers
if __package__:
    from .test_providers import Opener, Response, rpc
    from .test_research_routes import call_reply, route_reply, session_responses
else:
    from test_providers import Opener, Response, rpc
    from test_research_routes import call_reply, route_reply, session_responses


class ErrorOpener(Opener):
    def open(self, request, timeout):
        self.requests.append((request, timeout))
        item = next(self.responses)
        if isinstance(item, BaseException):
            raise item
        return item


def expired_session_error():
    return urllib.error.HTTPError(providers._URL, 404, "session expired", {"Mcp-Session-Id": "old-session"}, None)


def research_request():
    return {"query": "mock query", "include_domains": ["docs.example.org"]}


class ProviderSessionTests(unittest.TestCase):
    def run_research(self, opener, call_limit="2"):
        with patch.dict(os.environ, {"PRODUCK_API_KEY": "mock-only-key", "PROOFSEARCH_REQUEST_CALL_LIMIT": call_limit}), \
             patch.object(providers.urllib.request, "build_opener", return_value=opener), \
             patch.object(providers, "reserve_call", return_value=True) as reserve:
            result = providers.research_search(research_request())
        return result, reserve

    def test_expired_discovery_session_reinitializes_once_and_does_not_duplicate_charge(self):
        responses = [
            Response(rpc(1, {"protocolVersion": providers._VERSION, "capabilities": {"tools": {}}}), {"Mcp-Session-Id": "old-session"}),
            Response(b""),
            expired_session_error(),
            Response(rpc(9001, {"protocolVersion": providers._VERSION, "capabilities": {"tools": {}}}), {"Mcp-Session-Id": "new-session"}),
            Response(b""),
            route_reply(2, "tavily:post:/search"),
            call_reply(3, {"results": [{"url": "https://docs.example.org/guide", "title": "Guide", "content": "Snippet"}]}),
        ]
        opener = ErrorOpener(responses)
        (sources, failures, calls, warnings, trace), reserve = self.run_research(opener, call_limit="1")
        self.assertEqual(calls, 1)
        reserve.assert_called_once_with()
        self.assertTrue(sources)
        self.assertTrue(any("skipped" in item.get("reason", "") for item in failures))
        methods = [json.loads(req.data)["method"] for req, _ in opener.requests]
        self.assertEqual(methods.count("initialize"), 2)
        search_calls = [req for req, _ in opener.requests if json.loads(req.data).get("params", {}).get("name") == "search"]
        self.assertEqual(len(search_calls), 2)
        self.assertEqual(search_calls[0].get_header("Mcp-session-id"), "old-session")
        self.assertEqual(search_calls[1].get_header("Mcp-session-id"), "new-session")

    def test_discovery_reinitialization_is_once_only(self):
        responses = [
            Response(rpc(1, {"protocolVersion": providers._VERSION, "capabilities": {"tools": {}}}), {"Mcp-Session-Id": "old-session"}),
            Response(b""), expired_session_error(),
            Response(rpc(9001, {"protocolVersion": providers._VERSION, "capabilities": {"tools": {}}}), {"Mcp-Session-Id": "new-session"}),
            Response(b""), expired_session_error(),
        ]
        opener = ErrorOpener(responses)
        (sources, failures, calls, warnings, trace), reserve = self.run_research(opener)
        self.assertFalse(sources)
        self.assertTrue(failures)
        self.assertEqual(calls, 0)
        reserve.assert_not_called()
        self.assertEqual(sum(1 for req, _ in opener.requests if json.loads(req.data)["method"] == "initialize"), 2)
        self.assertEqual(sum(1 for req, _ in opener.requests if json.loads(req.data).get("params", {}).get("name") == "search"), 2)

    def test_execute_404_is_not_replayed_or_reinitialized(self):
        responses = session_responses(
            route_reply(2, "tavily:post:/search"),
            expired_session_error(),
        )
        opener = ErrorOpener(responses)
        (sources, failures, calls, warnings, trace), reserve = self.run_research(opener)
        self.assertFalse(sources)
        self.assertTrue(failures)
        self.assertEqual(calls, 1)
        reserve.assert_called_once_with()
        self.assertEqual(len(opener.requests), 4)
        self.assertEqual(sum(1 for req, _ in opener.requests if json.loads(req.data)["method"] == "initialize"), 1)

    def test_partial_firecrawl_metadata_is_rejected(self):
        responses = session_responses(
            route_reply(2, "tavily:post:/search"),
            call_reply(3, {"results": [{"url": "https://docs.example.org/guide", "title": "Guide", "content": "Snippet"}]}),
            route_reply(4, "firecrawl:post:/scrape"),
            call_reply(5, {"data": {"markdown": "Partial document", "metadata": {"url": "https://docs.example.org/guide", "partial": True}}}),
        )
        opener = ErrorOpener(responses)
        (sources, failures, calls, warnings, trace), reserve = self.run_research(opener)
        self.assertEqual(calls, 2)
        self.assertFalse(any(source.get("role") == "primary" for source in sources))
        self.assertTrue(any("Partial extraction" in failure["reason"] for failure in failures))
        self.assertEqual(reserve.call_count, 2)

    def test_firecrawl_missing_text_is_rejected(self):
        responses = session_responses(
            route_reply(2, "tavily:post:/search"),
            call_reply(3, {"results": [{"url": "https://docs.example.org/guide", "title": "Guide", "content": "Snippet"}]}),
            route_reply(4, "firecrawl:post:/scrape"),
            call_reply(5, {"data": {"metadata": {"url": "https://docs.example.org/guide"}}}),
        )
        opener = ErrorOpener(responses)
        (sources, failures, calls, warnings, trace), reserve = self.run_research(opener)
        self.assertEqual(calls, 2)
        self.assertFalse(any(source.get("role") == "primary" for source in sources))
        self.assertTrue(any("no text" in failure["reason"] for failure in failures))
        self.assertEqual(reserve.call_count, 2)


if __name__ == "__main__":
    unittest.main()
