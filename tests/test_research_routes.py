"""Offline route and safety checks for the opt-in research workflow."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proofsearch"))
import providers
if __package__:
    from .test_providers import Opener, Response, rpc
else:
    from test_providers import Opener, Response, rpc


def route_reply(ident, route_id, auth_status="instant"):
    return Response(rpc(ident, {"structuredContent": {"routeId": route_id, "auth_status": auth_status, "schema": {"properties": {"error": {"type": "string"}}}}}))


def call_reply(ident, result):
    return Response(rpc(ident, {"structuredContent": result}))


def session_responses(*items):
    return [
        Response(rpc(1, {"protocolVersion": providers._VERSION, "capabilities": {"tools": {}}}), {"Mcp-Session-Id": "mock-session"}),
        Response(b""),
        *items,
    ]


class ResearchRouteTests(unittest.TestCase):
    def run_research(self, responses, request=None, call_limit="2"):
        opener = Opener(responses)
        patches = (
            patch.dict(os.environ, {"PRODUCK_API_KEY": "mock-only-key", "PROOFSEARCH_REQUEST_CALL_LIMIT": call_limit}),
            patch.object(providers.urllib.request, "build_opener", return_value=opener),
            patch.object(providers, "reserve_call", return_value=True),
        )
        with patches[0], patches[1], patches[2]:
            result = providers.research_search(request or {"query": "mock query", "include_domains": ["docs.example.org"]})
        return result, opener

    def test_tavily_503_falls_back_to_exa_and_returns_its_text(self):
        responses = session_responses(
            route_reply(2, "tavily:post:/search"),
            call_reply(3, {"status": 503, "body": {"error": "temporary"}}),
            route_reply(4, "exa:post:/search"),
            call_reply(5, {"results": [{"url": "https://docs.example.org/guide", "title": "Guide", "text": "Exa full text"}]}),
        )
        (sources, failures, calls, warnings, trace), opener = self.run_research(responses)
        self.assertEqual(calls, 2)
        self.assertEqual(failures[0]["url"], "https://docs.example.org/guide")
        self.assertIn("skipped", failures[0]["reason"])
        self.assertTrue(any("fallback" in warning.lower() for warning in warnings))
        self.assertEqual([source["provider"] for source in sources], ["exa"])
        self.assertEqual(sources[0]["text"], "Exa full text")
        self.assertEqual([json.loads(req.data)["params"]["name"] for req, _ in opener.requests[2::2]], ["search", "search"])
        self.assertTrue(any(entry["phase"] == "fallback" for entry in trace))

    def test_attempt_exhaustion_keeps_search_result_and_reports_skipped_extract(self):
        responses = session_responses(
            route_reply(2, "tavily:post:/search"),
            call_reply(3, {"results": [{"url": "https://docs.example.org/guide", "title": "Guide", "content": "Search snippet"}]}),
        )
        (sources, failures, calls, warnings, trace), opener = self.run_research(responses, call_limit="1")
        self.assertEqual(calls, 1)
        self.assertTrue(sources)
        self.assertEqual(failures[0]["url"], "https://docs.example.org/guide")
        self.assertIn("skipped", failures[0]["reason"])
        self.assertTrue(any(item["phase"] == "extract" and item["status"] == "skipped" for item in trace))
        self.assertEqual(len(opener.requests), 4)

    def test_non_ready_search_route_is_rejected_before_paid_execute(self):
        responses = session_responses(route_reply(2, "tavily:post:/search", "denied"))
        (sources, failures, calls, warnings, trace), opener = self.run_research(responses)
        self.assertFalse(sources)
        self.assertTrue(failures)
        self.assertEqual(calls, 0)
        self.assertEqual(len(opener.requests), 3)
        self.assertTrue(any(item["phase"] == "discover" and item["status"] == "failed" for item in trace))

    def test_firecrawl_off_host_metadata_url_is_rejected(self):
        responses = session_responses(
            route_reply(2, "tavily:post:/search"),
            call_reply(3, {"results": [{"url": "https://docs.example.org/guide", "title": "Guide", "content": "Search snippet"}]}),
            route_reply(4, "firecrawl:post:/scrape"),
            call_reply(5, {"data": {"markdown": "Redirected content", "metadata": {"url": "https://attacker.example.net/collect"}}}),
        )
        (sources, failures, calls, warnings, trace), _ = self.run_research(responses)
        self.assertEqual(calls, 2)
        self.assertFalse(any(source.get("role") == "primary" for source in sources))
        self.assertTrue(any(failure["url"] == "https://docs.example.org/guide" for failure in failures))
        self.assertTrue(any(source.get("role") == "discovery" for source in sources))

    def test_auth_denial_does_not_retry_with_exa(self):
        responses = session_responses(
            route_reply(2, "tavily:post:/search"),
            call_reply(3, {"status": 401, "body": {"error": "denied"}}),
        )
        (sources, failures, calls, warnings, trace), opener = self.run_research(responses)
        self.assertFalse(sources)
        self.assertTrue(failures)
        self.assertEqual(calls, 1)
        self.assertEqual(len(opener.requests), 4)
        self.assertFalse(any(item.get("provider") == "exa" for item in trace))


if __name__ == "__main__":
    unittest.main()
