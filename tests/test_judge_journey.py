"""Offline end-to-end research journey through the public MCP stdio adapter."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proofsearch"))
import mcp_stdio
import providers
if __package__:
    from .test_providers import Opener, Response, rpc
    from .test_research_routes import call_reply, route_reply
else:
    from test_providers import Opener, Response, rpc
    from test_research_routes import call_reply, route_reply


DOC_URL = "https://docs.example.org/support/northstar-warranty"
PRIMARY_MARKDOWN = """# Northstar blender support

[Home](/) | [Products](/products) | [Accessories](/accessories) | [Contact](/contact)

## Limited warranty

Northstar countertop blenders are covered by a limited two-year warranty from the date of purchase. This warranty covers defects in materials and workmanship when the appliance is used in a household setting. Damage from misuse, commercial use, or unauthorized repairs is not covered.

## Get help

Keep your receipt and contact Northstar Support for service options. Support hours are Monday through Friday, 8:00 a.m. to 5:00 p.m. local time.
"""
WARRANTY_QUOTE = "Northstar countertop blenders are covered by a limited two-year warranty from the date of purchase."


def route_response(ident, route_id):
    return Response(rpc(ident, {"structuredContent": {
        "routeId": route_id, "auth_status": "instant", "method": "POST",
        "path": "/" + route_id.rsplit("/", 1)[-1],
        "schema": {"properties": {"error": {"type": "string"}}},
    }}))


def execute_response(ident, result):
    return Response(rpc(ident, {"structuredContent": result}))


def provider_responses(scrape_result):
    return [
        Response(rpc(1, {"protocolVersion": providers._VERSION, "capabilities": {"tools": {}}}), {"Mcp-Session-Id": "offline-session"}),
        Response(b""),
        route_response(2, "tavily:post:/search"),
        execute_response(3, {"results": [{
            "url": DOC_URL, "title": "Northstar blender limited warranty",
            "content": "Northstar countertop blenders have a limited two-year warranty covering defects in materials and workmanship.",
        }]}),
        route_response(4, "firecrawl:post:/scrape"),
        execute_response(5, scrape_result),
    ]


def tool_text(response):
    assert "result" in response, response
    return json.loads(response["result"]["content"][0]["text"])


class JudgeJourneyTests(unittest.TestCase):
    def setUp(self):
        self.adapter = mcp_stdio.Adapter(allow_live=True)
        self.addCleanup(self.adapter.close)
        initialized = self.adapter.dispatch({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "journey-test", "version": "1"}},
        })
        self.assertEqual(initialized["result"]["protocolVersion"], "2025-06-18")
        self.adapter.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def run_live_journey(self, scrape_result):
        opener = Opener(provider_responses(scrape_result))
        with patch.dict(os.environ, {
            "PRODUCK_API_KEY": "offline-mock-key",
            "PROOFSEARCH_REQUEST_CALL_LIMIT": "2",
        }), patch.object(providers.urllib.request, "build_opener", return_value=opener), \
             patch.object(providers, "reserve_call", return_value=True) as reserve:
            result = self.adapter.dispatch({
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "search", "arguments": {
                    "query": "Northstar blender warranty length and coverage",
                    "mode": "live", "workflow": "research",
                    "include_domains": ["docs.example.org"], "max_results": 3,
                    "max_pages": 3, "max_output_chars": 1800, "timeout_ms": 5000,
                }},
            })
        return tool_text(result), opener, reserve

    def test_discovery_search_extract_and_exact_quote_through_stdio(self):
        result, opener, reserve = self.run_live_journey({
            "data": {"markdown": PRIMARY_MARKDOWN, "metadata": {"url": DOC_URL, "partial": False}},
        })
        self.assertEqual(result["workflow"], "research")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["usage"]["calls"], 2)
        self.assertEqual(reserve.call_count, 2)
        self.assertTrue(any(step["phase"] == "extract" and step["status"] == "ok" for step in result["trace"]))
        primary = [item for item in result["evidence"] if item.get("role") == "primary"]
        self.assertTrue(primary)
        self.assertIn("limited two-year warranty", primary[0]["passage"])
        self.assertNotIn("Accessories", primary[0]["passage"])

        citation = self.adapter.dispatch({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "citation", "arguments": {
                "evidence_id": primary[0]["id"], "quote": WARRANTY_QUOTE,
            }},
        })
        checked = tool_text(citation)
        self.assertEqual((checked["integrity"], checked["quotation"]), ("verified", "exact"))
        self.assertEqual(len([req for req, _ in opener.requests if json.loads(req.data).get("params", {}).get("name") == "execute"]), 2)

    def test_failed_extraction_does_not_invent_primary_evidence(self):
        result, opener, reserve = self.run_live_journey({
            "data": {"success": False, "metadata": {"url": DOC_URL, "partial": True}},
        })
        self.assertEqual(result["usage"]["calls"], 2)
        self.assertEqual(reserve.call_count, 2)
        self.assertTrue(any(step["phase"] == "extract" and step["status"] == "failed" for step in result["trace"]))
        self.assertFalse(any(item.get("role") == "primary" for item in result["evidence"]))
        self.assertEqual(result["review"]["state"], "insufficient")
        self.assertTrue(result["failures"])
        self.assertTrue(all(json.loads(req.data).get("method") != "notifications/cancelled" for req, _ in opener.requests))


if __name__ == "__main__":
    unittest.main()
