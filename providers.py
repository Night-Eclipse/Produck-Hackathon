"""Bounded Produck adapter; research extraction is opt-in and exact-host only."""
import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from provider_budget import reserve as reserve_call
from urllib.parse import urlsplit

_URL = "https://agentic.tryproduck.com/mcp"
_LIMIT = 2_000_000
_VERSION = "2025-06-18"


class _Failure(Exception):
    def __init__(self, reason, retryable=False):
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise _Failure("MCP redirect rejected")


def _checked(value, provider="provider"):
    """Reject errors at each envelope, including nested provider HTTP status."""
    if isinstance(value, dict):
        for key in ("status", "statusCode", "status_code", "httpStatus", "http_status"):
            status = value.get(key)
            if isinstance(status, str) and status.isdigit():
                status = int(status)
            if isinstance(status, int) and not isinstance(status, bool) and not 200 <= status < 300:
                headers = value.get("headers")
                retry_after = isinstance(headers, dict) and any(str(k).lower() == "retry-after" for k in headers)
                raise _Failure(f"{provider} HTTP {status}", status in (429, 500, 502, 503, 504) and not retry_after)
            if isinstance(status, str) and status.lower() in ("error", "failed", "failure"):
                raise _Failure(f"{provider} error")
        if value.get("error") or value.get("isError"):
            raise _Failure(f"{provider} error")
        for item in value.values():
            _checked(item, provider)
    elif isinstance(value, list):
        for item in value:
            _checked(item, provider)


def _payload(result, provider="provider"):
    if not isinstance(result, dict):
        raise _Failure("MCP malformed response")
    if result.get("isError") or result.get("error"):
        raise _Failure("MCP tool error")
    obj = result.get("structuredContent")
    if obj is None:
        content = result.get("content")
        if not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict) or content[0].get("type") != "text":
            raise _Failure("MCP malformed content")
        obj = json.loads(content[0].get("text", ""))
    _checked(obj, provider)
    for _ in range(8):
        if isinstance(obj, list):
            if len(obj) != 1:
                raise _Failure("MCP unexpected call count")
            obj = obj[0]
        elif isinstance(obj, dict) and isinstance(obj.get("results"), list):
            return obj["results"]
        elif isinstance(obj, dict):
            for key in ("result", "data", "body", "output"):
                if isinstance(obj.get(key), (dict, list)):
                    obj = obj[key]
                    break
            else:
                raise _Failure("MCP missing results")
        else:
            raise _Failure("MCP malformed payload")
    raise _Failure("MCP excessive nesting")


def _safe_host(url):
    try:
        if not isinstance(url, str) or "\\" in url or any(ord(c) <= 32 or ord(c) == 127 for c in url):
            return None
        parsed = urlsplit(url)
        host = parsed.hostname
        if parsed.scheme.lower() != "https" or not host or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443):
            return None
        host = host.lower().rstrip(".")
        if not host or not host.isascii() or not re.fullmatch(r"[a-z0-9.-]+", host):
            return None
        labels = host.split(".")
        if (len(labels) < 2 or any(not label or label.startswith("-") or label.endswith("-") for label in labels)
                or labels[-1] in ("localhost", "local", "internal", "lan", "home", "test")
                or all(part.isdigit() or re.fullmatch(r"0x[0-9a-f]+", part) for part in labels)):
            return None
        try:
            ipaddress.ip_address(host)
            return None
        except ValueError:
            return host
    except (ValueError, TypeError):
        return None


def _matches(host, domains):
    return any(host == d.lower().strip().rstrip(".") or host.endswith("." + d.lower().strip().rstrip(".")) for d in domains if d.strip().rstrip("."))


def read_rpc_response(response, ident, deadline, cancelled=None):
    """Stop on the correlated SSE response, even when the stream stays open."""
    if ident is None:
        return None
    def check():
        if time.monotonic() >= deadline or (cancelled is not None and cancelled.is_set()):
            raise _Failure("MCP deadline exceeded or search cancelled")

    check()
    if "text/event-stream" in response.headers.get("Content-Type", "").lower():
        remaining, fields = _LIMIT, []
        while remaining > 0:
            line = response.readline(remaining + 1)
            check()
            remaining -= len(line)
            if remaining < 0 or not line:
                raise _Failure("MCP incomplete or oversized event stream")
            line = line.rstrip(b"\r\n")
            if line.startswith(b"data:"):
                fields.append(line[5:].removeprefix(b" "))
            elif not line and fields:
                data = b"\n".join(fields)
                fields.clear()
                if not data or data == b"[DONE]":
                    continue
                obj = json.loads(data)
                if (isinstance(obj, dict) and "method" not in obj
                        and type(obj.get("id")) is type(ident) and obj["id"] == ident):
                    break
        else:
            raise _Failure("MCP response budget exceeded")
    else:
        raw = response.read(_LIMIT + 1)
        check()
        if len(raw) > _LIMIT:
            raise _Failure("MCP response budget exceeded")
        obj = json.loads(raw)
    if (not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0"
            or type(obj.get("id")) is not type(ident) or obj["id"] != ident
            or "method" in obj):
        raise _Failure("MCP invalid rpc")
    if "error" in obj:
        raise _Failure("MCP RPC error")
    if not isinstance(obj.get("result"), dict):
        raise _Failure("MCP missing rpc result")
    return obj


def _connect(key, deadline, cancelled, attempt_limit, usage):
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    session_reinitialized = False

    def rpc(method, params, ident):
        nonlocal session_reinitialized
        remaining = deadline - time.monotonic()
        if remaining <= 0 or (cancelled is not None and cancelled.is_set()):
            raise _Failure("MCP deadline exceeded")
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if ident is not None:
            message["id"] = ident
        req = urllib.request.Request(_URL, json.dumps(message).encode("utf-8"), headers)
        try:
            if method == "tools/call" and params.get("name") == "execute":
                if usage["calls"] >= int(attempt_limit):
                    raise _Failure('Per-request provider attempt allowance exhausted')
                if not reserve_call():
                    raise _Failure('Daily provider attempt allowance exhausted or unavailable')
                remaining = deadline - time.monotonic()
                if remaining <= 0 or (cancelled is not None and cancelled.is_set()):
                    raise _Failure('MCP deadline exceeded or search cancelled')
                usage["calls"] += 1
            with opener.open(req, timeout=remaining) as response:
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    headers["Mcp-Session-Id"] = session
                obj = read_rpc_response(response, ident, deadline, cancelled)
                return obj["result"] if obj is not None else None
        except urllib.error.HTTPError as exc:
            status = exc.code
            retry_after = exc.headers and exc.headers.get("Retry-After") is not None
            exc.close()
            # MCP session recovery is safe only for the read-only route lookup.
            # Never replay execute: a transport/session error can follow billing.
            if (status == 404 and method == "tools/call" and params.get("name") == "search"
                    and headers.get("Mcp-Session-Id") and not session_reinitialized):
                session_reinitialized = True
                headers.pop("Mcp-Session-Id", None)
                init = rpc("initialize", {"protocolVersion": _VERSION, "capabilities": {}, "clientInfo": {"name": "proofsearch", "version": "0.1"}}, 9001)
                if not isinstance(init, dict) or init.get("protocolVersion") != _VERSION or not isinstance(init.get("capabilities", {}).get("tools"), dict):
                    raise _Failure("MCP session reinitialization failed")
                headers["MCP-Protocol-Version"] = _VERSION
                rpc("notifications/initialized", {}, None)
                return rpc(method, params, ident)
            raise _Failure(f"MCP HTTP {status}", status in (429, 500, 502, 503, 504) and not retry_after) from None
        except (TimeoutError, socket.timeout, urllib.error.URLError):
            raise _Failure("MCP transport failure", True) from None

    init = rpc("initialize", {"protocolVersion": _VERSION, "capabilities": {}, "clientInfo": {"name": "proofsearch", "version": "0.1"}}, 1)
    if init.get("protocolVersion") != _VERSION:
        raise _Failure("MCP protocol mismatch")
    if not isinstance(init.get("capabilities", {}).get("tools"), dict):
        raise _Failure("MCP server lacks tool capability")
    headers["MCP-Protocol-Version"] = _VERSION
    rpc("notifications/initialized", {}, None)
    return rpc


def _route_ready(route, route_id):
    """Apply the shared fixed-route identity and readiness checks."""
    readiness = str(route.get("auth_status", "")).lower() if isinstance(route, dict) else ""
    path = route_id.split(":")[-1]
    return bool(isinstance(route, dict) and route.get("routeId") == route_id
        and str(route.get("method", "POST")).upper() == "POST"
        and route.get("path", path) == path
        and readiness in ("instant", "public", "ready", "ok", "authenticated", "connected"))


def probe_routes(key):
    """Check fixed Produck route readiness using read-only MCP route lookups."""
    routes = {"tavily": False, "exa": False, "firecrawl": False}
    if not isinstance(key, str) or not key:
        return {"verified": False, "routes": routes, "message": "Produck credential unavailable."}
    deadline = time.monotonic() + 15
    try:
        rpc = _connect(key, deadline, None, "1", {"calls": 0})
    except Exception:
        return {"verified": False, "routes": routes, "message": "Produck MCP connection failed."}
    for index, (provider, route_id) in enumerate((("tavily", "tavily:post:/search"), ("exa", "exa:post:/search"), ("firecrawl", "firecrawl:post:/scrape")), start=2):
        if time.monotonic() >= deadline:
            break
        try:
            code = "async () => await produck.getRoute(" + json.dumps(route_id) + ")"
            result = rpc("tools/call", {"name": "search", "arguments": {"code": code}}, index)
            payload = result.get("structuredContent") if isinstance(result, dict) else None
            if payload is None and isinstance(result, dict):
                content = result.get("content")
                if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict) and content[0].get("type") == "text":
                    payload = json.loads(content[0].get("text", ""))
            for _ in range(8):
                if isinstance(payload, dict) and "result" in payload:
                    payload = payload["result"]
                else:
                    break
            routes[provider] = bool(isinstance(result, dict) and not result.get("isError")
                and not result.get("error") and _route_ready(payload, route_id))
        except Exception:
            routes[provider] = False
    ready = any(routes.values())
    return {"verified": ready, "routes": routes, "message": "At least one provider route is ready." if ready else "No provider routes are ready."}


def live_search(request):
    """Return sources, failures, attempted provider calls, and warnings."""
    key = request.get("_provider_key", os.environ.get("PRODUCK_API_KEY", ""))
    if not key:
        return [], [{"url": "", "reason": "Produck credential unavailable"}], 0, []
    usage = {"calls": 0}
    warnings = []
    try:
        query = request.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 4000:
            raise _Failure("invalid query")
        timeout_ms = request.get("timeout_ms", 15000)
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not 1000 <= timeout_ms <= 30000:
            raise _Failure("invalid timeout")
        max_results = request.get("max_results", 5)
        if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= 10:
            raise _Failure("invalid result limit")
        max_pages = request.get('max_pages', 5)
        if type(max_pages) is not int or not 1 <= max_pages <= 5:
            raise _Failure('invalid page limit')
        limit = min(3, max_results, max_pages)
        body = {"query": query, "search_depth": "basic", "max_results": limit,
                "include_answer": False, "include_raw_content": "text", "include_usage": True,
                "include_published_date": True, "chunks_per_source": 1}
        exa_body = {"query": query, "numResults": limit, "contents": {"text": {"maxCharacters": 8000}}}
        for name, exa_name in (("include_domains", "includeDomains"), ("exclude_domains", "excludeDomains")):
            if name in request:
                value = request[name]
                if not isinstance(value, list) or len(value) > 20 or any(not isinstance(x, str) or len(x) > 253 for x in value):
                    raise _Failure("invalid domain filter")
                body[name] = value
                exa_body[exa_name] = value
        if request.get("published_after"):
            body["start_date"] = request["published_after"]
            exa_body["startPublishedDate"] = request["published_after"]
        deadline = min(time.monotonic() + timeout_ms / 1000, request.get('_deadline', float('inf')))
        cancelled = request.get('_cancelled')
        attempt_limit = os.environ.get('PROOFSEARCH_REQUEST_CALL_LIMIT', '2')
        if attempt_limit not in ('1', '2'):
            raise _Failure('Invalid provider attempt limit configuration')
        rpc = _connect(key, deadline, cancelled, attempt_limit, usage)
        for provider, call_body in (("tavily", body), ("exa", exa_body)):
            call = {"route_id": provider + ":post:/search", "body": call_body}
            code = 'async () => { const out=[]; out.push(await produck.call(' + json.dumps(call, ensure_ascii=True) + '));return out; }'
            try:
                if time.monotonic() >= deadline:
                    raise _Failure("MCP deadline exceeded")
                results = _payload(rpc("tools/call", {"name": "execute", "arguments": {"code": code}}, 2 if provider == "tavily" else 3), provider)
                if len(results) > limit:
                    raise _Failure("provider result budget exceeded")
                break
            except _Failure as exc:
                if provider != "tavily" or not exc.retryable or time.monotonic() >= deadline:
                    raise
                warnings.append(exc.reason + "; trying Exa fallback.")
        sources = []
        for item in results:
            if not isinstance(item, dict):
                raise _Failure("provider malformed result")
            url, title = item.get("url"), item.get("title", "")
            raw = item.get("raw_content") if provider == "tavily" else item.get("text")
            snippet = item.get("content") if provider == "tavily" else (item.get("text") or item.get("snippet"))
            has_text = isinstance(raw, str) and bool(raw.strip())
            text = raw if has_text else snippet
            blocked = item.get('access_status') in (
                'locked', 'login_required', 'blocked', 'paywall_suspected', 'empty_shell', 'unsupported')
            if blocked:
                text = ''
            if (not isinstance(url, str) or not isinstance(title, str)
                    or not isinstance(text, str) or (not blocked and not text.strip())):
                continue
            host = _safe_host(url)
            if not host or (request.get("include_domains") and not _matches(host, request["include_domains"])) or _matches(host, request.get("exclude_domains", [])):
                continue
            if key in url or key in title or key in text:
                continue
            source = {"url": url, "title": title, "text": text, "provider": provider, "retrieval_mode": "extract" if has_text else "snippet"}
            if item.get('access_status') in ('ok', 'unknown', 'partial', 'locked', 'login_required', 'blocked', 'paywall_suspected', 'empty_shell', 'unsupported'):
                source['access_status'] = item['access_status']
            source['truncated'] = item.get('truncated') is True
            for target, fields in (("published_at", ("published_date", "publishedDate", "published_at")), ("retrieved_at", ("retrieved_at", "retrievedAt"))):
                for field in fields:
                    value = item.get(field)
                    if isinstance(value, str) and key not in value:
                        source[target] = value
                        break
            sources.append(source)
        warnings.append("Search snippets and extracted text are provider-supplied; cost is unknown.")
        return sources, [], usage["calls"], warnings
    except _Failure as exc:
        return [], [{"url": "", "reason": exc.reason}], usage["calls"], warnings
    except Exception:
        return [], [{"url": "", "reason": "Produck search failed or returned an invalid response"}], usage["calls"], warnings


def research_search(request):
    """Opt-in search plus one exact-host Firecrawl extraction.

    The ordinary ``live_search`` contract is intentionally unchanged. This
    workflow bounds paid provider calls to the existing one-or-two allowance;
    each execution is preceded by a separate read-only route lookup.
    """
    trace = []
    warnings = []
    failures = []
    usage = {"calls": 0}
    key = request.get("_provider_key", os.environ.get("PRODUCK_API_KEY", ""))
    if not key:
        return [], [{"url": "", "reason": "Produck credential unavailable"}], 0, [], trace
    started = time.monotonic()
    try:
        query = request.get("query")
        domains = request.get("include_domains")
        if not isinstance(query, str) or not query.strip() or len(query) > 4000:
            raise _Failure("invalid query")
        if (not isinstance(domains, list) or len(domains) != 1 or not isinstance(domains[0], str)
                or not re.fullmatch(r"(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}", domains[0])):
            raise _Failure("research workflow requires one exact include_domains host")
        domain = domains[0].lower().rstrip(".")
        if _safe_host("https://" + domain) != domain:
            raise _Failure("research domain is not a safe public host")
        timeout_ms = request.get("timeout_ms", 15000)
        if type(timeout_ms) is not int or not 1000 <= timeout_ms <= 30000:
            raise _Failure("invalid timeout")
        max_results = request.get("max_results", 5)
        max_pages = request.get("max_pages", 5)
        if type(max_results) is not int or not 1 <= max_results <= 10 or type(max_pages) is not int or not 1 <= max_pages <= 5:
            raise _Failure("invalid result limit")
        limit = min(3, max_results, max_pages)
        deadline = min(started + timeout_ms / 1000, request.get("_deadline", float("inf")))
        cancelled = request.get("_cancelled")
        attempt_limit = os.environ.get("PROOFSEARCH_REQUEST_CALL_LIMIT", "2")
        if attempt_limit not in ("1", "2"):
            raise _Failure("Invalid provider attempt limit configuration")
        rpc = _connect(key, deadline, cancelled, attempt_limit, usage)
        next_id = 2

        def unwrap_tool(result, discovery=False):
            if not isinstance(result, dict) or result.get("isError") or result.get("error"):
                raise _Failure("MCP tool error")
            payload = result.get("structuredContent")
            if payload is None:
                content = result.get("content")
                if not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict) or content[0].get("type") != "text":
                    raise _Failure("MCP malformed content")
                try:
                    payload = json.loads(content[0].get("text", ""))
                except (TypeError, ValueError):
                    raise _Failure("MCP malformed content") from None
            # Route schemas can legitimately describe error fields.
            if not discovery:
                _checked(payload)
            for _ in range(8):
                if isinstance(payload, dict) and "result" in payload:
                    payload = payload["result"]
                else:
                    return payload
            raise _Failure("MCP excessive nesting")

        def discover(route_id, ident):
            code = "async () => await produck.getRoute(" + json.dumps(route_id) + ")"
            result = rpc("tools/call", {"name": "search", "arguments": {"code": code}}, ident)
            route = unwrap_tool(result, discovery=True)
            if not _route_ready(route, route_id):
                raise _Failure("Fixed provider route unavailable or not ready")

        def invoke(provider, route_id, body):
            nonlocal next_id, before
            start = time.monotonic()
            discovery_id = next_id
            next_id += 1
            status = "failed"
            try:
                discover(route_id, discovery_id)
                status = "ok"
            finally:
                before = time.monotonic()
                trace.append(dict(phase="discover", provider=provider, status=status,
                                  elapsed_ms=int((before-start)*1000), route=route_id,
                                  detail="Route ready." if status == "ok" else "Route lookup failed."))
            call = {"route_id": route_id, "body": body}
            code = "async () => await produck.call(" + json.dumps(call, ensure_ascii=True) + ")"
            execute_id = next_id
            next_id += 1
            result = rpc("tools/call", {"name": "execute", "arguments": {"code": code}}, execute_id)
            payload = unwrap_tool(result)
            _checked(payload, provider)
            return payload

        def extract_markdown(value, depth=0):
            if depth > 8:
                return None
            if isinstance(value, dict):
                if value.get("success") is False:
                    raise _Failure("Extraction unsuccessful")
                metadata = value.get("metadata", {})
                if not isinstance(metadata, dict):
                    raise _Failure("Invalid extraction metadata")
                if metadata.get("partial") is True:
                    raise _Failure("Partial extraction rejected")
                for fields in (value, metadata):
                    for field in ("url", "sourceURL", "finalURL", "finalUrl", "sourceUrl"):
                        if field in fields and _safe_host(fields[field]) != domain:
                            raise _Failure("Extraction host mismatch")
                text = value.get("markdown")
                if isinstance(text, str) and text.strip():
                    return text
                for field in ("data", "body", "result", "results", "output"):
                    if field in value:
                        found = extract_markdown(value[field], depth + 1)
                        if found:
                            return found
            elif isinstance(value, list) and len(value) <= 3:
                for item in value:
                    found = extract_markdown(item, depth + 1)
                    if found:
                        return found
            return None

        search_body = {"query": query, "search_depth": "basic", "max_results": limit, "include_domains": [domain], "include_answer": False, "include_raw_content": False, "include_usage": True}
        search_results = None
        provider = "tavily"
        routes = (("tavily", "tavily:post:/search"), ("exa", "exa:post:/search"))
        # An explicit alternate start avoids repeating a degraded search route.
        # Preserve the second attempt for extraction whenever the search succeeds.
        if request.get("search_provider") == "exa":
            routes = routes[1:]
        for candidate, route_id in routes:
            before = time.monotonic()
            try:
                raw = invoke(candidate, route_id, search_body if candidate == "tavily" else {"query": query, "numResults": limit, "includeDomains": [domain], "contents": {"text": {"maxCharacters": 8000}}})
                results = _payload({"structuredContent": raw}, candidate)
                if len(results) > limit:
                    raise _Failure("provider result budget exceeded")
                search_results, provider = results, candidate
                trace.append({"phase": "search", "provider": candidate, "status": "ok", "elapsed_ms": int((time.monotonic()-before)*1000), "detail": "Bounded exact-host web search completed.", "route": route_id})
                break
            except _Failure as exc:
                trace.append({"phase": "search", "provider": candidate, "status": "failed", "elapsed_ms": int((time.monotonic()-before)*1000), "detail": "Search route failed." if not exc.retryable else "Search route failed; fallback considered.", "route": route_id})
                if candidate != "tavily" or not exc.retryable or time.monotonic() >= deadline or usage["calls"] >= int(attempt_limit):
                    raise
                warnings.append("Tavily search failed; trying Exa fallback.")
                trace.append({"phase": "fallback", "provider": "exa", "status": "ok", "elapsed_ms": 0, "detail": "Eligible search fallback selected.", "route": "exa:post:/search"})
        if search_results is None:
            raise _Failure("search failed")
        sources = []
        candidates = []
        for item in search_results:
            if not isinstance(item, dict):
                continue
            url, title = item.get("url"), item.get("title", "")
            host = _safe_host(url) if isinstance(url, str) else None
            snippet = item.get("content") if provider == "tavily" else (item.get("text") or item.get("snippet"))
            if host != domain or not isinstance(title, str) or not isinstance(snippet, str) or not snippet.strip():
                continue
            if key in url or key in title or key in snippet:
                continue
            source = {"url": url, "title": title, "text": snippet, "provider": provider, "retrieval_mode": "snippet", "role": "discovery"}
            sources.append(source)
            candidates.append((url, title))
        if not candidates:
            raise _Failure("No eligible exact-host results")
        if candidates and usage["calls"] < int(attempt_limit) and time.monotonic() < deadline:
            url, title = candidates[0]
            # Only the already validated exact-host HTTPS URL enters the fixed scrape route.
            if _safe_host(url) == domain:
                before = time.monotonic()
                try:
                    parsed_url = urlsplit(url)
                    clean_url = parsed_url._replace(query="", fragment="").geturl()
                    raw = invoke("firecrawl", "firecrawl:post:/scrape", {"url": clean_url, "formats": ["markdown"]})
                    text = extract_markdown(raw)
                    if not isinstance(text, str) or not text.strip():
                        raise _Failure("extraction returned no text")
                    if key in text:
                        raise _Failure("credential-shaped provider output rejected")
                    # Put the primary page first so downstream page limits retain it.
                    sources.insert(0, {"url": clean_url, "title": title, "text": text, "provider": "firecrawl", "retrieval_mode": "extract", "role": "primary"})
                    trace.append({"phase": "extract", "provider": "firecrawl", "status": "ok", "elapsed_ms": int((time.monotonic()-before)*1000), "detail": "Primary page extracted from the selected exact host.", "route": "firecrawl:post:/scrape"})
                except Exception as exc:
                    failures.append({"url": clean_url, "reason": exc.reason if isinstance(exc, _Failure) else "Primary page extraction failed"})
                    trace.append({"phase": "extract", "provider": "firecrawl", "status": "failed", "elapsed_ms": int((time.monotonic()-before)*1000), "detail": "Primary page extraction failed.", "route": "firecrawl:post:/scrape"})
                    warnings.append("Primary page extraction failed; discovery snippets are partial results.")
        elif candidates:
            failures.append({"url": candidates[0][0], "reason": "Primary page extraction skipped by provider-call allowance or deadline"})
            warnings.append("Primary page extraction skipped because the provider-call allowance or deadline was exhausted.")
            trace.append({"phase": "extract", "provider": "firecrawl", "status": "skipped", "elapsed_ms": 0, "detail": "Provider-call allowance or deadline exhausted.", "route": "firecrawl:post:/scrape"})
        warnings.append("Search snippets and page extraction are provider-supplied; cost is unknown.")
        return sources, failures, usage["calls"], warnings, trace
    except _Failure as exc:
        warnings.append("Research workflow returned partial results." if 'sources' in locals() and sources else "")
        warnings = [warning for warning in warnings if warning]
        return locals().get("sources", []), failures + [{"url": "", "reason": exc.reason}], usage["calls"], warnings, trace
    except Exception:
        return locals().get("sources", []), failures + [{"url": "", "reason": "Produck research workflow failed or returned an invalid response"}], usage["calls"], warnings, trace
