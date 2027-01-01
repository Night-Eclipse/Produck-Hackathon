import unittest
from unittest.mock import patch
import providers


def ready(route_id):
    return {"structuredContent": {"routeId": route_id, "method": "POST",
                                  "path": route_id.split(":")[-1], "auth_status": "ready"}}


class ProbeTests(unittest.TestCase):
    def enter_patch(self, replacement):
        handle = patch.object(providers, '_connect', replacement)
        handle.start()
        self.addCleanup(handle.stop)

    def test_probe_checks_three_routes_with_search_only(self):
        seen = []

        def connect(key, deadline, cancelled, attempt_limit, usage):
            assert key == "credential"
            assert attempt_limit == "1"
            def rpc(method, params, ident):
                seen.append((method, params["name"], params["arguments"]["code"]))
                route = ("tavily:post:/search", "exa:post:/search", "firecrawl:post:/scrape")[ident - 2]
                return ready(route)
            return rpc

        self.enter_patch(connect)
        result = providers.probe_routes("credential")
        assert result["verified"] is True
        assert all(result["routes"].values())
        assert len(seen) == 3
        assert all(m == "tools/call" and name == "search" and "getRoute(" in code
                   for m, name, code in seen)
        assert all("execute" not in code for _, _, code in seen)


    def test_probe_keeps_partial_availability_and_sanitizes_errors(self):
        def connect(*args):
            def rpc(method, params, ident):
                if ident == 2:
                    raise RuntimeError("secret credential leaked")
                return ready("exa:post:/search")
            return rpc
        self.enter_patch(connect)
        result = providers.probe_routes("secret credential")
        assert result == {"verified": True,
                          "routes": {"tavily": False, "exa": True, "firecrawl": False},
                          "message": "At least one provider route is ready."}
        assert "secret" not in result["message"]


    def test_probe_connection_failure_is_sanitized(self):
        self.enter_patch(lambda *args: (_ for _ in ()).throw(RuntimeError("key")))
        result = providers.probe_routes("key")
        assert result["verified"] is False
        assert result["routes"] == {"tavily": False, "exa": False, "firecrawl": False}
        assert "key" not in result["message"]


    def test_probe_auth_failure_does_not_echo_credential(self):
        def connect(*args):
            def rpc(*args):
                raise providers._Failure("MCP HTTP 401")
            return rpc
        self.enter_patch(connect)
        result = providers.probe_routes("sensitive-key")
        assert not result["verified"]
        assert result["routes"] == {"tavily": False, "exa": False, "firecrawl": False}
        assert "sensitive-key" not in result["message"]
