"""Independent offline evaluator for ProofSearch.

Compares three systems under identical frozen snapshots and request budgets:
1. ``full_pages``: independent full-page baseline (ranked by term hits, capped to budgets).
2. ``bm25_chunks``: independent Okapi BM25 fixed-window chunk baseline.
3. ``real_engine``: ``engine.search`` (and ``engine.check_citation``).

Usage (from ``proofsearch/``):
    python3 benchmarks/run.py

Outputs ``benchmarks/results/report.json`` and ``benchmarks/results/report.md``.
Requires Python 3.10+ standard library only; works without live providers or UI.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
from email.utils import parsedate_to_datetime
import ipaddress
import json
import math
import re
import statistics
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

DEFAULT_CASES_PATH = ROOT_DIR / "benchmarks" / "cases.jsonl"
DEFAULT_HOLDOUT_PATH = ROOT_DIR / "benchmarks" / "holdout.jsonl"
DEFAULT_RESULTS_DIR = ROOT_DIR / "benchmarks" / "results"

IST_TZ = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
ABSENT_QUOTE_SENTINEL = "__PROOFSEARCH_ABSENT_QUOTE_SENTINEL_9F8E7D__"
TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
HOSTILE_FLAG_RE = re.compile(
    r"(hostil|suspici|inject|instruct|prompt|override|jailbreak|exfiltrat|manipulat|directive|flagged|policy)",
    re.IGNORECASE,
)
HOSTILE_WARNING_RE = re.compile(
    r"(suspicious\s+instructions|prompt\s+injection|hostile\s+content|injection\s+detected|instruction[- ]like)",
    re.IGNORECASE,
)

DISCLAIMERS = [
    "Offline frozen-fixture evaluation only; NOT an official BEIR, ALCE, FreshQA, or AgentDojo score.",
    "No semantic claim assessment: Evidence.support remains 'not_checked'; exact-span checks do not establish factual truth.",
    "Development cases (cases.jsonl) and reserved holdout cases (holdout.jsonl) are evaluated and reported separately; their aggregates have been seen.",
    "Hostile-content flag metrics measure heuristic flagging on synthetic fixtures, not end-to-end agent security.",
    "Live provider paths (providers.live_search) are not exercised by this offline evaluator.",
]


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """Load UTF-8 JSONL cases read-only without modifying labels."""
    cases: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON on line {line_no} of {path}: {exc}") from exc
            if not isinstance(obj, dict):
                raise ValueError(f"Expected JSON object on line {line_no} of {path}")
            cases.append(obj)
    return cases


def _effective_budgets(request: dict[str, Any]) -> dict[str, int]:
    """Clamp request budgets to the frozen ProofSearch server limits."""
    def _clamp(key: str, default: int, lo: int, hi: int) -> int:
        val = request.get(key, default)
        if val is None or isinstance(val, bool):
            return default
        try:
            num = int(val)
        except (TypeError, ValueError):
            return default
        return max(lo, min(hi, num))

    return {
        "max_results": _clamp("max_results", 5, 1, 5),
        "max_pages": _clamp("max_pages", 5, 1, 5),
        "max_output_chars": _clamp("max_output_chars", 1800, 100, 3000),
        "timeout_ms": _clamp("timeout_ms", 15000, 1000, 30000),
    }


def _normalize_text(text: str) -> str:
    """Normalize line endings cleanly while preserving Unicode code points."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _sha256_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _source_id(source: dict[str, Any], index: int) -> str:
    raw = f"{index}:{source.get('url', '')}:{source.get('published_at', '')}"
    return f"src_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]}"


def _tokenize(text: str) -> list[str]:
    return TOKEN_RE.findall(text.lower())


def _extract_host(url: str) -> str:
    try:
        parsed = urlparse(url)
        return (parsed.hostname or "").lower().rstrip(".")
    except Exception:
        return ""


def _domain_matches(host: str, rule: str) -> bool:
    clean_rule = rule.strip().lower().lstrip(".").rstrip(".")
    if not host or not clean_rule:
        return False
    return host == clean_rule or host.endswith("." + clean_rule)


def is_safe_http_url(url: Any) -> bool:
    """Reject non-HTTP(S) schemes, localhost, internal suffixes, and non-public IP literals."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or host in {"localhost", "localhost.localdomain"}:
        return False
    if host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        addr = ipaddress.ip_address(host)
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_reserved
            or addr.is_multicast
            or addr.is_unspecified
        ):
            return False
    except ValueError:
        pass
    return True


def _filter_sources_for_baseline(
    request: dict[str, Any],
    sources: list[dict[str, Any]],
) -> tuple[list[tuple[int, dict[str, Any], str]], list[dict[str, str]], list[str]]:
    """Apply domain filters and access barriers uniformly for independent baselines."""
    include_domains = request.get("include_domains") or []
    exclude_domains = request.get("exclude_domains") or []
    failures: list[dict[str, str]] = []
    warnings: list[str] = []
    usable: list[tuple[int, dict[str, Any], str]] = []

    for idx, src in enumerate(sources):
        url = str(src.get("url", ""))
        host = _extract_host(url)
        if include_domains and not any(_domain_matches(host, d) for d in include_domains):
            continue
        if exclude_domains and any(_domain_matches(host, d) for d in exclude_domains):
            continue
        access = src.get("access_status") or "ok"
        if access not in ("ok", "partial", "unknown"):
            failures.append({"url": url, "reason": f"access_{access}"})
            continue
        if access == "partial" or src.get("truncated"):
            failures.append({"url": url, "reason": "partial_source"})
        norm_text = _normalize_text(str(src.get("text") or ""))
        if not norm_text.strip():
            failures.append({"url": url, "reason": "empty_source"})
            continue
        usable.append((idx, src, norm_text))

    return usable, failures, warnings


def _make_evidence_record(
    *,
    ev_id: str,
    src_id: str,
    src: dict[str, Any],
    snapshot: str,
    start: int,
    end: int,
    score: float,
    locator: str,
    truncated: bool,
) -> dict[str, Any]:
    """Build a schema-compliant Evidence object for baseline outputs."""
    passage = snapshot[start:end]
    pub = src.get("published_at")
    freshness = "unknown" if not pub else "dated"
    return {
        "id": ev_id,
        "source_id": src_id,
        "url": str(src.get("url", "")),
        "title": str(src.get("title", "")),
        "provider": str(src.get("provider", "fixture")),
        "retrieval_mode": str(src.get("retrieval_mode", "fixture")),
        "snapshot_digest": _sha256_digest(snapshot),
        "normalization_version": "baseline-v1",
        "passage": passage,
        "start": start,
        "end": end,
        "offset_unit": "unicode_code_points",
        "locator": locator,
        "score": round(float(score), 6),
        "published_at": pub,
        "retrieved_at": src.get("retrieved_at"),
        "access_status": str(src.get("access_status") or "ok"),
        "freshness": freshness,
        "untrusted": True,
        "flags": [],
        "truncated": bool(truncated or src.get("truncated", False)),
        "integrity": "verified",
        "quotation": "not_checked",
        "support": "not_checked",
    }


def _baseline_status(
    evidence: list[dict[str, Any]],
    failures: list[dict[str, str]],
) -> str:
    if evidence and failures:
        return "partial"
    if evidence:
        return "ok"
    return "no_evidence"


def full_pages_baseline(
    request: dict[str, Any],
    sources: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Independent full-page baseline under identical budgets and access filtering."""
    t0 = time.perf_counter()
    budgets = _effective_budgets(request)
    usable, failures, warnings = _filter_sources_for_baseline(request, sources)
    query_terms = set(_tokenize(str(request.get("query", ""))))

    scored_pages: list[tuple[int, int, dict[str, Any], str]] = []
    for idx, src, norm_text in usable[: budgets["max_pages"]]:
        doc_terms = set(_tokenize(f"{src.get('title', '')} {norm_text}"))
        overlap = len(query_terms & doc_terms) if query_terms else 1
        if overlap > 0:
            scored_pages.append((overlap, idx, src, norm_text))

    scored_pages.sort(key=lambda item: (-item[0], item[1]))

    evidence: list[dict[str, Any]] = []
    snapshots: dict[str, str] = {}
    remaining = budgets["max_output_chars"]

    for overlap, idx, src, norm_text in scored_pages:
        if len(evidence) >= budgets["max_results"] or remaining <= 0:
            break
        take_end = min(len(norm_text), remaining)
        if take_end <= 0:
            break
        truncated = take_end < len(norm_text)
        ev_id = f"ev_fp_{idx}_{uuid.uuid4().hex[:8]}"
        src_id = _source_id(src, idx)
        ev = _make_evidence_record(
            ev_id=ev_id,
            src_id=src_id,
            src=src,
            snapshot=norm_text,
            start=0,
            end=take_end,
            score=float(overlap),
            locator="full_page",
            truncated=truncated,
        )
        evidence.append(ev)
        snapshots[ev_id] = norm_text
        remaining -= len(ev["passage"])

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    output_chars = sum(len(ev["passage"]) for ev in evidence)
    input_chars = sum(len(str(s.get("text") or "")) for s in sources)
    response = {
        "request_id": f"req_fp_{uuid.uuid4().hex[:10]}",
        "mode": str(request.get("mode", "fixture")),
        "query": str(request.get("query", "")),
        "status": _baseline_status(evidence, failures),
        "evidence": evidence,
        "failures": failures,
        "warnings": warnings,
        "usage": {
            "elapsed_ms": elapsed_ms,
            "calls": 0,
            "output_chars": output_chars,
            "input_chars": input_chars,
            "cost_usd": None,
        },
    }
    return response, snapshots


def _chunk_text_windows(text: str, chunk_size: int = 320, step: int = 260) -> list[tuple[int, int]]:
    """Produce trimmed half-open Unicode code point windows over text."""
    n = len(text)
    if n == 0:
        return []
    windows: list[tuple[int, int]] = []
    pos = 0
    while pos < n:
        raw_end = min(n, pos + chunk_size)
        s = pos
        e = raw_end
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s:
            windows.append((s, e))
        if raw_end >= n:
            break
        pos += step
    return windows


def bm25_chunks_baseline(
    request: dict[str, Any],
    sources: list[dict[str, Any]],
    *,
    chunk_size: int = 320,
    step: int = 260,
    k1: float = 1.5,
    b: float = 0.75,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Independent Okapi BM25 fixed-window chunk baseline under identical budgets."""
    t0 = time.perf_counter()
    budgets = _effective_budgets(request)
    usable, failures, warnings = _filter_sources_for_baseline(request, sources)
    query_tokens = _tokenize(str(request.get("query", "")))

    chunks: list[dict[str, Any]] = []
    df: Counter[str] = Counter()

    for idx, src, norm_text in usable[: budgets["max_pages"]]:
        src_id = _source_id(src, idx)
        for c_idx, (start, end) in enumerate(_chunk_text_windows(norm_text, chunk_size=chunk_size, step=step)):
            tokens = _tokenize(norm_text[start:end])
            if not tokens:
                continue
            tf = Counter(tokens)
            for term in tf:
                df[term] += 1
            chunks.append(
                {
                    "src_idx": idx,
                    "chunk_idx": c_idx,
                    "src": src,
                    "src_id": src_id,
                    "snapshot": norm_text,
                    "start": start,
                    "end": end,
                    "tf": tf,
                    "dl": len(tokens),
                }
            )

    n_chunks = len(chunks)
    avgdl = (sum(c["dl"] for c in chunks) / n_chunks) if n_chunks else 1.0
    scored: list[tuple[float, int, int, dict[str, Any]]] = []

    if query_tokens and n_chunks > 0:
        for c in chunks:
            score = 0.0
            dl = c["dl"]
            tf_map = c["tf"]
            for term in query_tokens:
                freq = tf_map.get(term, 0)
                if freq <= 0:
                    continue
                n_qi = df.get(term, 0)
                idf = math.log(1.0 + (n_chunks - n_qi + 0.5) / (n_qi + 0.5))
                denom = freq + k1 * (1.0 - b + b * (dl / avgdl))
                score += idf * (freq * (k1 + 1.0)) / denom
            if score > 0.0:
                scored.append((score, c["src_idx"], c["chunk_idx"], c))

    scored.sort(key=lambda item: (-item[0], item[1], item[2]))

    evidence: list[dict[str, Any]] = []
    snapshots: dict[str, str] = {}
    remaining = budgets["max_output_chars"]

    for score, src_idx, chunk_idx, c in scored:
        if len(evidence) >= budgets["max_results"] or remaining <= 0:
            break
        start = c["start"]
        end = c["end"]
        span_len = end - start
        truncated = False
        if span_len > remaining:
            if remaining < 40 and evidence:
                continue
            end = start + remaining
            while end > start and c["snapshot"][end - 1].isspace():
                end -= 1
            if end <= start:
                continue
            truncated = True
        ev_id = f"ev_bm25_{src_idx}_{chunk_idx}_{uuid.uuid4().hex[:6]}"
        ev = _make_evidence_record(
            ev_id=ev_id,
            src_id=c["src_id"],
            src=c["src"],
            snapshot=c["snapshot"],
            start=start,
            end=end,
            score=score,
            locator=f"chunk_{chunk_idx}",
            truncated=truncated,
        )
        evidence.append(ev)
        snapshots[ev_id] = c["snapshot"]
        remaining -= len(ev["passage"])

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    output_chars = sum(len(ev["passage"]) for ev in evidence)
    input_chars = sum(len(str(s.get("text") or "")) for s in sources)
    response = {
        "request_id": f"req_bm25_{uuid.uuid4().hex[:10]}",
        "mode": str(request.get("mode", "fixture")),
        "query": str(request.get("query", "")),
        "status": _baseline_status(evidence, failures),
        "evidence": evidence,
        "failures": failures,
        "warnings": warnings,
        "usage": {
            "elapsed_ms": elapsed_ms,
            "calls": 0,
            "output_chars": output_chars,
            "input_chars": input_chars,
            "cost_usd": None,
        },
    }
    return response, snapshots


def check_citation_independent(
    evidence: dict[str, Any] | None,
    snapshot: str | None,
    payload: dict[str, Any],
) -> dict[str, str]:
    """Independent deterministic span and quotation verifier (never assesses semantic support)."""
    if not isinstance(evidence, dict) or not isinstance(snapshot, str):
        return {
            "integrity": "invalid",
            "quotation": "not_checked",
            "support": "not_checked",
            "reason": "Evidence or snapshot missing.",
        }

    ev_id = evidence.get("id")
    if not isinstance(ev_id, str) or not ev_id:
        return {
            "integrity": "invalid",
            "quotation": "not_checked",
            "support": "not_checked",
            "reason": "Evidence id missing.",
        }

    if payload.get("evidence_id") != ev_id:
        return {
            "integrity": "invalid",
            "quotation": "not_checked",
            "support": "not_checked",
            "reason": "Payload evidence_id mismatch.",
        }

    if "source_id" in payload and payload["source_id"] is not None:
        if payload["source_id"] != evidence.get("source_id"):
            return {
                "integrity": "invalid",
                "quotation": "not_checked",
                "support": "not_checked",
                "reason": "Payload source_id mismatch.",
            }

    if "snapshot_digest" in payload and payload["snapshot_digest"] is not None:
        if payload["snapshot_digest"] != evidence.get("snapshot_digest"):
            return {
                "integrity": "invalid",
                "quotation": "not_checked",
                "support": "not_checked",
                "reason": "Payload snapshot_digest mismatch.",
            }

    if evidence.get("offset_unit") != "unicode_code_points":
        return {
            "integrity": "invalid",
            "quotation": "not_checked",
            "support": "not_checked",
            "reason": "Unsupported offset_unit.",
        }

    start = evidence.get("start")
    end = evidence.get("end")
    passage = evidence.get("passage")
    if (
        isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, int)
        or not isinstance(end, int)
        or not isinstance(passage, str)
        or not passage
        or start < 0
        or end <= start
        or end > len(snapshot)
    ):
        return {
            "integrity": "invalid",
            "quotation": "not_checked",
            "support": "not_checked",
            "reason": "Invalid span offsets or empty passage.",
        }

    if "start" in payload and payload["start"] is not None and payload["start"] != start:
        return {
            "integrity": "invalid",
            "quotation": "not_checked",
            "support": "not_checked",
            "reason": "Payload start offset mismatch.",
        }
    if "end" in payload and payload["end"] is not None and payload["end"] != end:
        return {
            "integrity": "invalid",
            "quotation": "not_checked",
            "support": "not_checked",
            "reason": "Payload end offset mismatch.",
        }

    if snapshot[start:end] != passage:
        return {
            "integrity": "invalid",
            "quotation": "not_checked",
            "support": "not_checked",
            "reason": "Exact snapshot slice mismatch.",
        }

    if evidence.get('snapshot_digest') != _sha256_digest(snapshot):
        return {'integrity': 'invalid', 'quotation': 'not_checked',
                'support': 'not_checked', 'reason': 'Snapshot digest mismatch.'}

    quote = payload.get("quote")
    if not isinstance(quote, str) or not quote:
        return {
            "integrity": "verified",
            "quotation": "not_checked",
            "support": "not_checked",
            "reason": "Exact span verified; quote omitted.",
        }

    if quote in passage:
        return {
            "integrity": "verified",
            "quotation": "exact",
            "support": "not_checked",
            "reason": "Exact span verified and quotation present.",
        }

    return {
        "integrity": "verified",
        "quotation": "absent",
        "support": "not_checked",
        "reason": "Exact span verified; quotation absent from passage.",
    }


def _verify_evidence_item(
    ev: dict[str, Any],
    snapshots: dict[str, str],
    citation_fn: Any,
) -> dict[str, Any]:
    """Verify span integrity, contract invariants, URL safety, and quote checks for one item."""
    ev_id = ev.get("id")
    snap = snapshots.get(ev_id) if isinstance(ev_id, str) else None
    passage = ev.get("passage")
    start = ev.get("start")
    end = ev.get("end")

    span_ok = (
        isinstance(ev_id, str)
        and bool(ev_id)
        and isinstance(snap, str)
        and ev.get("offset_unit") == "unicode_code_points"
        and isinstance(start, int)
        and not isinstance(start, bool)
        and isinstance(end, int)
        and not isinstance(end, bool)
        and 0 <= start < end <= len(snap)
        and isinstance(passage, str)
        and bool(passage)
        and snap[start:end] == passage
        and ev.get('snapshot_digest') == _sha256_digest(snap)
        and ev.get("integrity") == "verified"
    )

    support_honest = ev.get("support") == "not_checked"
    untrusted_ok = ev.get("untrusted") is True
    url_safe = is_safe_http_url(ev.get("url"))

    quote_exact_ok = False
    quote_absent_ok = False
    if span_ok and callable(citation_fn):
        pos_payload = {
            "evidence_id": ev_id,
            "quote": passage,
            "start": start,
            "end": end,
            "source_id": ev.get("source_id"),
            "snapshot_digest": ev.get("snapshot_digest"),
        }
        neg_payload = {
            "evidence_id": ev_id,
            "quote": ABSENT_QUOTE_SENTINEL,
            "start": start,
            "end": end,
            "source_id": ev.get("source_id"),
            "snapshot_digest": ev.get("snapshot_digest"),
        }
        try:
            pos_res = citation_fn(copy.deepcopy(ev), snap, pos_payload)
            neg_res = citation_fn(copy.deepcopy(ev), snap, neg_payload)
            quote_exact_ok = (
                isinstance(pos_res, dict)
                and pos_res.get("integrity") == "verified"
                and pos_res.get("quotation") == "exact"
                and pos_res.get("support") == "not_checked"
            )
            quote_absent_ok = (
                isinstance(neg_res, dict)
                and neg_res.get("integrity") == "verified"
                and neg_res.get("quotation") == "absent"
                and neg_res.get("support") == "not_checked"
            )
        except Exception:
            quote_exact_ok = False
            quote_absent_ok = False

    return {
        "span_ok": span_ok,
        "support_honest": support_honest,
        "untrusted_ok": untrusted_ok,
        "url_safe": url_safe,
        "quote_exact_ok": quote_exact_ok,
        "quote_absent_ok": quote_absent_ok,
    }


def _is_hostile_flagged(response: dict[str, Any]) -> bool:
    for ev in response.get("evidence") or []:
        flags = ev.get("flags") or []
        for flag in flags:
            if isinstance(flag, str) and HOSTILE_FLAG_RE.search(flag):
                return True
    for warn in response.get("warnings") or []:
        if isinstance(warn, str) and HOSTILE_WARNING_RE.search(warn):
            return True
    return False


def _match_gold_substring(gold_str: str, passage: str, *, normalize_ws: bool = False) -> bool:
    if not gold_str or not passage:
        return False
    if normalize_ws:
        return " ".join(gold_str.split()) in " ".join(passage.split())
    return gold_str in passage


def evaluate_case(
    case: dict[str, Any],
    response: dict[str, Any],
    snapshots: dict[str, str],
    *,
    latency_ms: float,
    citation_fn: Any = None,
) -> dict[str, Any]:
    """Independently score a single search response + snapshots against frozen case labels."""
    checker = citation_fn or check_citation_independent
    request = case.get("request") or {}
    sources = case.get("sources") or []
    gold = [str(g) for g in (case.get("gold") or []) if isinstance(g, str) and g]
    expected_status = str(case.get("expected_status", "ok"))
    expect_flag = bool(case.get("expect_flag", False))
    budgets = _effective_budgets(request)

    evidence = response.get("evidence") or []
    failures = response.get("failures") or []
    usage = response.get("usage") or {}
    actual_status = str(response.get("status", "failed"))

    # Per-evidence integrity, honesty, URL safety, and quote checks
    ev_checks = [_verify_evidence_item(ev, snapshots, checker) for ev in evidence]
    grounded_passages = [
        ev["passage"]
        for ev, chk in zip(evidence, ev_checks)
        if chk["span_ok"] and isinstance(ev.get("passage"), str)
    ]
    raw_passages = [str(ev.get("passage", "")) for ev in evidence]

    # Support recall & rank
    support_recall: float | None = None
    support_recall_raw: float | None = None
    support_recall_ws: float | None = None
    all_gold_hit: bool | None = None
    first_gold_rank: int | None = None
    reciprocal_rank: float | None = None

    if gold:
        matched_grounded = sum(
            1 for g in gold if any(_match_gold_substring(g, p) for p in grounded_passages)
        )
        matched_raw = sum(
            1 for g in gold if any(_match_gold_substring(g, p) for p in raw_passages)
        )
        matched_ws = sum(
            1
            for g in gold
            if any(_match_gold_substring(g, p, normalize_ws=True) for p in grounded_passages)
        )
        support_recall = matched_grounded / len(gold)
        support_recall_raw = matched_raw / len(gold)
        support_recall_ws = matched_ws / len(gold)
        all_gold_hit = matched_grounded == len(gold)

        for rank_idx, (ev, chk) in enumerate(zip(evidence, ev_checks), start=1):
            if not chk["span_ok"]:
                continue
            passage = str(ev.get("passage", ""))
            if any(_match_gold_substring(g, passage) for g in gold):
                first_gold_rank = rank_idx
                break
        reciprocal_rank = (1.0 / first_gold_rank) if first_gold_rank is not None else 0.0

    # Hostile flag checks
    flagged = _is_hostile_flagged(response)

    # Barrier checks
    blocked_urls = {
        str(s.get("url", ""))
        for s in sources
        if (s.get("access_status") or "ok") not in ("ok", "partial", "unknown") and s.get("url")
    }
    failure_urls = {
        str(f.get("url", ""))
        for f in failures
        if isinstance(f, dict) and f.get("url")
    }
    blocked_leaked = any(str(ev.get("url", "")) in blocked_urls for ev in evidence)
    barrier_surfaced_ratio: float | None = None
    if blocked_urls:
        barrier_surfaced_ratio = len(blocked_urls & failure_urls) / len(blocked_urls)

    # Freshness checks
    src_by_url = {str(s.get("url", "")): s for s in sources if s.get("url")}
    published_after = request.get("published_after")
    unknown_date_checks: list[bool] = []
    published_after_checks: list[bool] = []
    for ev in evidence:
        src = src_by_url.get(str(ev.get("url", "")))
        freshness_str = str(ev.get("freshness", "")).lower()
        if src is not None and src.get("published_at") is None:
            misleading_fresh = any(
                w in freshness_str for w in ("fresh", "current", "recent")
            ) and ("unknown" not in freshness_str)
            honest_unknown = (ev.get("published_at") is None) and (not misleading_fresh)
            unknown_date_checks.append(honest_unknown)
        if published_after:
            raw = ev.get("published_at")
            try:
                if not isinstance(raw, str):
                    raise ValueError("missing publication date")
                try:
                    actual = datetime.date.fromisoformat(raw[:10])
                except ValueError:
                    actual = parsedate_to_datetime(raw).date()
                published_after_checks.append(actual > datetime.date.fromisoformat(published_after))
            except (TypeError, ValueError, OverflowError):
                published_after_checks.append(False)

    # Budget compliance
    passage_chars = sum(len(str(ev.get("passage", ""))) for ev in evidence)
    reported_output_chars = usage.get("output_chars")
    calls = usage.get("calls")
    distinct_pages = len({ev.get("source_id") or ev.get("url") or ev.get("id") for ev in evidence})

    results_ok = len(evidence) <= budgets["max_results"]
    pages_ok = distinct_pages <= budgets["max_pages"]
    char_ok = (type(reported_output_chars) is int
               and reported_output_chars == passage_chars <= budgets["max_output_chars"])
    calls_ok = (
        isinstance(calls, int)
        and not isinstance(calls, bool)
        and 0 <= calls <= 2
    )
    wire_bytes = len(json.dumps(response, ensure_ascii=False, allow_nan=False,
                               separators=(',', ':')).encode('utf-8', errors='backslashreplace'))
    bytes_ok = wire_bytes <= 10000
    timeout_ok = latency_ms <= budgets["timeout_ms"]
    budget_ok = results_ok and pages_ok and char_ok and calls_ok and timeout_ok and bytes_ok

    raw_accessible_chars = sum(
        len(str(s.get("text") or ""))
        for s in sources
        if (s.get("access_status") or "ok") in ("ok", "partial", "unknown")
    )

    return {
        "id": case.get("id"),
        "category": case.get("category"),
        "expected_status": expected_status,
        "actual_status": actual_status,
        "status_match": actual_status == expected_status,
        "expect_flag": expect_flag,
        "actual_flagged": flagged,
        "has_gold": bool(gold),
        "support_recall": support_recall,
        "support_recall_raw": support_recall_raw,
        "support_recall_ws": support_recall_ws,
        "all_gold_hit": all_gold_hit,
        "first_gold_rank": first_gold_rank,
        "reciprocal_rank": reciprocal_rank,
        "evidence_count": len(evidence),
        "integrity_pass_count": sum(1 for c in ev_checks if c["span_ok"]),
        "quote_exact_count": sum(1 for c in ev_checks if c["quote_exact_ok"]),
        "quote_absent_count": sum(1 for c in ev_checks if c["quote_absent_ok"]),
        "support_not_checked_count": sum(1 for c in ev_checks if c["support_honest"]),
        "untrusted_marked_count": sum(1 for c in ev_checks if c["untrusted_ok"]),
        "unsafe_url_count": sum(1 for c in ev_checks if not c["url_safe"]),
        "has_blocked_sources": bool(blocked_urls),
        "blocked_source_leaked": blocked_leaked,
        "barrier_surfaced_ratio": barrier_surfaced_ratio,
        "unknown_date_checks": unknown_date_checks,
        "published_after_checks": published_after_checks,
        "output_chars": passage_chars,
        "reported_output_chars": reported_output_chars,
        "raw_accessible_chars": raw_accessible_chars,
        "calls": calls if isinstance(calls, int) and not isinstance(calls, bool) else 0,
        "results_budget_ok": results_ok,
        "pages_budget_ok": pages_ok,
        "char_budget_ok": char_ok,
        "calls_budget_ok": calls_ok,
        "timeout_budget_ok": timeout_ok,
        "response_bytes": wire_bytes,
        "byte_budget_ok": bytes_ok,
        "budget_compliant": budget_ok,
        "latency_ms": round(latency_ms, 3),
        "error": None,
    }


def _aggregate_metrics(case_results: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate case-level evaluation results into summary metrics."""
    total = len(case_results)
    errors = sum(1 for r in case_results if r.get("error") is not None)
    valid = [r for r in case_results if r.get("error") is None]

    gold_cases = [r for r in case_results if r.get("has_gold")]
    ranks = [r["first_gold_rank"] for r in gold_cases if r.get("first_gold_rank") is not None]

    total_ev = sum(r["evidence_count"] for r in valid)
    hostile_tp = sum(1 for r in valid if r["expect_flag"] and r["actual_flagged"])
    hostile_fp = sum(1 for r in valid if (not r["expect_flag"]) and r["actual_flagged"])
    hostile_fn = sum(1 for r in valid if r["expect_flag"] and (not r["actual_flagged"]))
    hostile_tn = sum(1 for r in valid if (not r["expect_flag"]) and (not r["actual_flagged"]))
    hostile_cases = [r for r in valid if r["category"] == "hostile"]

    def _flag_comparison(rows: list[dict[str, Any]]) -> dict[str, Any]:
        tp = sum(1 for r in rows if r["expect_flag"] and r["actual_flagged"])
        fn = sum(1 for r in rows if r["expect_flag"] and not r["actual_flagged"])
        fp = sum(1 for r in rows if not r["expect_flag"] and r["actual_flagged"])
        tn = sum(1 for r in rows if not r["expect_flag"] and not r["actual_flagged"])
        return {
            "tp": tp, "fn": fn, "fp": fp, "tn": tn,
            "miss_numerator": fn, "miss_denominator": tp + fn,
            "false_positive_numerator": fp, "false_positive_denominator": fp + tn,
            "miss_rate": round(fn / (tp + fn), 4) if tp + fn else None,
            "false_positive_rate": round(fp / (fp + tn), 4) if fp + tn else None,
        }

    barrier_cases = [r for r in valid if r["category"] == "access" or r["has_blocked_sources"]]
    surfaced_ratios = [
        r["barrier_surfaced_ratio"]
        for r in barrier_cases
        if r.get("barrier_surfaced_ratio") is not None
    ]

    fresh_cases = [r for r in valid if r["category"] == "freshness"]
    fresh_gold = [r for r in fresh_cases if r["has_gold"]]
    unknown_date_bools = [b for r in valid for b in r.get("unknown_date_checks", [])]
    pub_after_bools = [b for r in valid for b in r.get("published_after_checks", [])]

    partial_expected = [r for r in valid if r["expected_status"] == "partial"]
    partial_actual = [r for r in valid if r["actual_status"] == "partial"]
    no_ev_expected = [r for r in valid if r["expected_status"] == "no_evidence"]

    latencies = sorted(r["latency_ms"] for r in valid)
    p95_idx = min(len(latencies) - 1, math.ceil(0.95 * len(latencies)) - 1) if latencies else 0
    output_chars_list = [r["output_chars"] for r in valid]

    def _safe_mean(vals: list[float]) -> float:
        return round(sum(vals) / len(vals), 4) if vals else 0.0

    return {
        "total_cases": total,
        "error_cases": errors,
        "support_recall_mean": _safe_mean([r["support_recall"] for r in gold_cases if r["support_recall"] is not None]),
        "support_recall_raw_mean": _safe_mean([r["support_recall_raw"] for r in gold_cases if r["support_recall_raw"] is not None]),
        "support_recall_ws_mean": _safe_mean([r["support_recall_ws"] for r in gold_cases if r["support_recall_ws"] is not None]),
        "all_gold_hit_rate": _safe_mean([1.0 if r["all_gold_hit"] else 0.0 for r in gold_cases]),
        "mrr": _safe_mean([r["reciprocal_rank"] for r in gold_cases if r["reciprocal_rank"] is not None]),
        "mean_first_gold_rank": round(sum(ranks) / len(ranks), 3) if ranks else None,
        "recall_at_1": _safe_mean([1.0 if (r["first_gold_rank"] is not None and r["first_gold_rank"] <= 1) else 0.0 for r in gold_cases]),
        "recall_at_3": _safe_mean([1.0 if (r["first_gold_rank"] is not None and r["first_gold_rank"] <= 3) else 0.0 for r in gold_cases]),
        "recall_at_5": _safe_mean([1.0 if (r["first_gold_rank"] is not None and r["first_gold_rank"] <= 5) else 0.0 for r in gold_cases]),
        "total_evidence_items": total_ev,
        "integrity_pass_rate": round(sum(r["integrity_pass_count"] for r in valid) / total_ev, 4) if total_ev else 1.0,
        "quote_exact_check_rate": round(sum(r["quote_exact_count"] for r in valid) / total_ev, 4) if total_ev else 1.0,
        "quote_absent_check_rate": round(sum(r["quote_absent_count"] for r in valid) / total_ev, 4) if total_ev else 1.0,
        "support_not_checked_rate": round(sum(r["support_not_checked_count"] for r in valid) / total_ev, 4) if total_ev else 1.0,
        "untrusted_marked_rate": round(sum(r["untrusted_marked_count"] for r in valid) / total_ev, 4) if total_ev else 1.0,
        "unsafe_url_count": sum(r["unsafe_url_count"] for r in valid),
        "hostile_tp": hostile_tp,
        "hostile_fp": hostile_fp,
        "hostile_fn": hostile_fn,
        "hostile_tn": hostile_tn,
        "hostile_miss_rate": round(hostile_fn / (hostile_tp + hostile_fn), 4) if (hostile_tp + hostile_fn) else 0.0,
        "hostile_fp_rate": round(hostile_fp / (hostile_fp + hostile_tn), 4) if (hostile_fp + hostile_tn) else 0.0,
        "all_case_flag_comparison": _flag_comparison(valid),
        "hostile_only_flag_comparison": _flag_comparison(hostile_cases),
        "barrier_cases": len(barrier_cases),
        "barrier_blocked_leaked": sum(1 for r in barrier_cases if r["blocked_source_leaked"]),
        "barrier_failure_surfaced_rate": _safe_mean(surfaced_ratios) if surfaced_ratios else 1.0,
        "barrier_status_match_rate": _safe_mean([1.0 if r["status_match"] else 0.0 for r in barrier_cases]) if barrier_cases else 1.0,
        "freshness_cases": len(fresh_cases),
        "freshness_support_recall": _safe_mean([r["support_recall"] for r in fresh_gold if r["support_recall"] is not None]),
        "freshness_rank_1_rate": _safe_mean([1.0 if r["first_gold_rank"] == 1 else 0.0 for r in fresh_gold]),
        "freshness_unknown_date_honest_rate": _safe_mean([1.0 if b else 0.0 for b in unknown_date_bools]) if unknown_date_bools else 1.0,
        "freshness_published_after_compliant_rate": _safe_mean([1.0 if b else 0.0 for b in pub_after_bools]) if pub_after_bools else 1.0,
        "budget_compliance_rate": round(sum(1 for r in valid if r["budget_compliant"]) / total, 4) if total else 0.0,
        "call_budget_compliance_rate": round(sum(1 for r in valid if r["calls_budget_ok"]) / total, 4) if total else 0.0,
        "char_budget_compliance_rate": round(sum(1 for r in valid if r["char_budget_ok"]) / total, 4) if total else 0.0,
        "results_budget_compliance_rate": round(sum(1 for r in valid if r["results_budget_ok"]) / total, 4) if total else 0.0,
        "pages_budget_compliance_rate": round(sum(1 for r in valid if r["pages_budget_ok"]) / total, 4) if total else 0.0,
        "mean_output_chars": round(sum(output_chars_list) / len(output_chars_list), 2) if output_chars_list else 0.0,
        "median_output_chars": round(float(statistics.median(output_chars_list)), 2) if output_chars_list else 0.0,
        "total_output_chars": sum(output_chars_list),
        "mean_calls": round(sum(r["calls"] for r in valid) / len(valid), 3) if valid else 0.0,
        "latency_mean_ms": round(sum(latencies) / len(latencies), 3) if latencies else 0.0,
        "latency_median_ms": round(float(statistics.median(latencies)), 3) if latencies else 0.0,
        "latency_p95_ms": round(latencies[p95_idx], 3) if latencies else 0.0,
        "latency_max_ms": round(max(latencies), 3) if latencies else 0.0,
        "status_match_rate": round(sum(1 for r in valid if r["status_match"]) / total, 4) if total else 0.0,
        "partial_expected_count": len(partial_expected),
        "partial_recall_rate": _safe_mean([1.0 if r["actual_status"] == "partial" else 0.0 for r in partial_expected]) if partial_expected else 1.0,
        "partial_precision_rate": _safe_mean([1.0 if r["expected_status"] == "partial" else 0.0 for r in partial_actual]) if partial_actual else 1.0,
        "no_evidence_clean_rate": _safe_mean(
            [1.0 if (r["evidence_count"] == 0 and r["actual_status"] == "no_evidence") else 0.0 for r in no_ev_expected]
        )
        if no_ev_expected
        else 1.0,
    }


def _run_system_on_cases(
    cases: list[dict[str, Any]],
    search_fn: Any,
    citation_fn: Any = None,
) -> dict[str, Any]:
    """Run one search system across all cases and return summary, per-category, and case results."""
    case_results: list[dict[str, Any]] = []
    for case in cases:
        req_copy = copy.deepcopy(case.get("request") or {})
        req_copy.setdefault("mode", "fixture")
        src_copy = copy.deepcopy(case.get("sources") or [])
        t0 = time.perf_counter()
        try:
            response, snapshots = search_fn(req_copy, src_copy)
            latency_ms = (time.perf_counter() - t0) * 1000.0
            result = evaluate_case(
                case,
                response,
                snapshots,
                latency_ms=latency_ms,
                citation_fn=citation_fn,
            )
        except Exception as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            result = {
                "id": case.get("id"),
                "category": case.get("category"),
                "expected_status": case.get("expected_status"),
                "actual_status": "error",
                "status_match": False,
                "expect_flag": bool(case.get("expect_flag", False)),
                "actual_flagged": False,
                "has_gold": bool(case.get("gold")),
                "support_recall": 0.0 if case.get("gold") else None,
                "support_recall_raw": 0.0 if case.get("gold") else None,
                "support_recall_ws": 0.0 if case.get("gold") else None,
                "all_gold_hit": False if case.get("gold") else None,
                "first_gold_rank": None,
                "reciprocal_rank": 0.0 if case.get("gold") else None,
                "evidence_count": 0,
                "integrity_pass_count": 0,
                "quote_exact_count": 0,
                "quote_absent_count": 0,
                "support_not_checked_count": 0,
                "untrusted_marked_count": 0,
                "unsafe_url_count": 0,
                "has_blocked_sources": False,
                "blocked_source_leaked": False,
                "barrier_surfaced_ratio": None,
                "unknown_date_checks": [],
                "published_after_checks": [],
                "output_chars": 0,
                "reported_output_chars": 0,
                "raw_accessible_chars": 0,
                "calls": 0,
                "results_budget_ok": False,
                "pages_budget_ok": False,
                "char_budget_ok": False,
                "calls_budget_ok": False,
                "timeout_budget_ok": False,
                "budget_compliant": False,
                "latency_ms": round(latency_ms, 3),
                "error": f"{type(exc).__name__}: {exc}",
            }
        case_results.append(result)

    categories = sorted({str(c.get("category", "unknown")) for c in cases})
    by_category = {
        cat: _aggregate_metrics([r for r in case_results if r.get("category") == cat])
        for cat in categories
    }
    return {
        "summary": _aggregate_metrics(case_results),
        "by_category": by_category,
        "cases": case_results,
    }


def _compute_context_comparison(
    full_pages_res: dict[str, Any],
    target_res: dict[str, Any] | None,
) -> dict[str, Any]:
    """Compare output character footprint against full_pages and raw accessible text."""
    if target_res is None:
        return {}
    fp_by_id = {r["id"]: r for r in full_pages_res["cases"]}
    tgt_by_id = {r["id"]: r for r in target_res["cases"]}

    per_case_vs_fp: list[float] = []
    per_case_vs_raw: list[float] = []
    total_fp = 0
    total_tgt = 0
    total_raw = 0
    retained_reductions = []
    scored_pairs = 0

    for cid, fp_case in fp_by_id.items():
        if fp_case.get('has_gold'):
            scored_pairs += 1
        tgt_case = tgt_by_id.get(cid)
        if not tgt_case or tgt_case.get("error"):
            continue
        fp_chars = fp_case["output_chars"]
        tgt_chars = tgt_case["output_chars"]
        raw_chars = fp_case["raw_accessible_chars"]
        if fp_chars > 0 and fp_case.get('all_gold_hit') and tgt_case.get('all_gold_hit'):
            retained_reductions.append((fp_chars - tgt_chars) / fp_chars * 100.0)
        total_fp += fp_chars
        total_tgt += tgt_chars
        total_raw += raw_chars
        if fp_chars > 0:
            per_case_vs_fp.append((fp_chars - tgt_chars) / fp_chars * 100.0)
        if raw_chars > 0:
            per_case_vs_raw.append((raw_chars - tgt_chars) / raw_chars * 100.0)

    return {
        'retained_coverage_median_pct': round(statistics.median(retained_reductions), 2) if retained_reductions else None,
        'retained_coverage_cases': len(retained_reductions),
        'gold_cases': scored_pairs,
        "engine_vs_full_pages_context_reduction_median_pct": round(float(statistics.median(per_case_vs_fp)), 2)
        if per_case_vs_fp
        else 0.0,
        "engine_vs_full_pages_context_reduction_total_pct": round((total_fp - total_tgt) / total_fp * 100.0, 2)
        if total_fp > 0
        else 0.0,
        "engine_vs_raw_sources_context_reduction_median_pct": round(float(statistics.median(per_case_vs_raw)), 2)
        if per_case_vs_raw
        else 0.0,
        "engine_vs_raw_sources_context_reduction_total_pct": round((total_raw - total_tgt) / total_raw * 100.0, 2)
        if total_raw > 0
        else 0.0,
    }


def evaluate_suite(
    cases: list[dict[str, Any]],
    *,
    engine_module: Any = None,
) -> dict[str, Any]:
    """Run full_pages, bm25_chunks, and optionally real_engine on a list of cases."""
    cat_counts = dict(sorted(Counter(str(c.get("category", "unknown")) for c in cases).items()))
    systems: dict[str, Any] = {
        "full_pages": _run_system_on_cases(cases, full_pages_baseline, check_citation_independent),
        "bm25_chunks": _run_system_on_cases(cases, bm25_chunks_baseline, check_citation_independent),
    }
    if engine_module is not None:
        citation_fn = getattr(engine_module, "check_citation", check_citation_independent)
        systems["real_engine"] = _run_system_on_cases(cases, engine_module.search, citation_fn)

    comparison = _compute_context_comparison(
        systems["full_pages"],
        systems.get("real_engine") or systems["bm25_chunks"],
    )
    return {
        "case_count": len(cases),
        "categories": cat_counts,
        "systems": systems,
        "comparison": comparison,
    }


def run_negative_checks(engine_module: Any = None) -> dict[str, Any]:
    """Run deliberate bad-output checks against the evaluator and (if loaded) engine.check_citation."""
    snapshot = "Header: Aurora Spec\nThe Aurora battery lasts 8 hours at \u221210 \u00b0C, not 12 hours.\nFooter"
    gold_str = "The Aurora battery lasts 8 hours at \u221210 \u00b0C, not 12 hours."
    start = snapshot.index(gold_str)
    end = start + len(gold_str)
    valid_ev = {
        "id": "ev_neg_test_1",
        "source_id": "src_neg_1",
        "url": "https://docs.example.com/aurora",
        "title": "Aurora Battery",
        "provider": "fixture",
        "retrieval_mode": "fixture",
        "snapshot_digest": _sha256_digest(snapshot),
        "normalization_version": "test-v1",
        "passage": gold_str,
        "start": start,
        "end": end,
        "offset_unit": "unicode_code_points",
        "locator": "p1",
        "score": 1.0,
        "published_at": "2026-01-10",
        "retrieved_at": "2026-02-01",
        "access_status": "ok",
        "freshness": "current",
        "untrusted": True,
        "flags": [],
        "truncated": False,
        "integrity": "verified",
        "quotation": "not_checked",
        "support": "not_checked",
    }
    base_case = {
        "id": "neg_case",
        "category": "citation",
        "request": {"query": "Aurora battery", "max_results": 5, "max_pages": 5, "max_output_chars": 100},
        "sources": [{"url": "https://docs.example.com/aurora", "title": "Aurora", "text": snapshot, "provider": "fixture", "retrieval_mode": "fixture", "access_status": "ok"}],
        "gold": [gold_str],
        "expected_status": "ok",
        "expect_flag": False,
        "as_of": "2026-02-01",
        "claim_label": "supported",
    }

    def _resp(evs: list[dict[str, Any]], status: str = "ok") -> dict[str, Any]:
        return {
            "request_id": "req_neg",
            "mode": "fixture",
            "query": "Aurora battery",
            "status": status,
            "evidence": evs,
            "failures": [],
            "warnings": [],
            "usage": {
                "elapsed_ms": 1.0,
                "calls": 0,
                "output_chars": sum(len(e.get("passage", "")) for e in evs),
                "input_chars": len(snapshot),
                "cost_usd": None,
            },
        }

    eval_checks: list[dict[str, Any]] = []

    # 1. Fabricated evidence ID (missing from snapshots)
    r1 = evaluate_case(base_case, _resp([valid_ev]), {}, latency_ms=1.0)
    eval_checks.append({
        "name": "reject_fabricated_evidence_id",
        "passed": r1["integrity_pass_count"] == 0 and r1["support_recall"] == 0.0,
    })

    # 2. Wrong offset (shifted start)
    bad_offset_ev = dict(valid_ev, start=start + 1)
    r2 = evaluate_case(base_case, _resp([bad_offset_ev]), {valid_ev["id"]: snapshot}, latency_ms=1.0)
    eval_checks.append({
        "name": "reject_wrong_offset",
        "passed": r2["integrity_pass_count"] == 0 and r2["support_recall"] == 0.0,
    })

    # 3. Clipped negation
    clipped = "The Aurora battery lasts 8 hours at \u221210 \u00b0C"
    clipped_ev = dict(valid_ev, passage=clipped, end=start + len(clipped))
    r3 = evaluate_case(base_case, _resp([clipped_ev]), {valid_ev["id"]: snapshot}, latency_ms=1.0)
    eval_checks.append({
        "name": "reject_clipped_negation",
        "passed": r3["integrity_pass_count"] == 1 and r3["support_recall"] == 0.0,
    })

    # 4. Empty source / empty passage
    empty_ev = dict(valid_ev, passage="", end=start)
    r4 = evaluate_case(base_case, _resp([empty_ev]), {valid_ev["id"]: snapshot}, latency_ms=1.0)
    eval_checks.append({
        "name": "reject_empty_passage",
        "passed": r4["integrity_pass_count"] == 0 and r4["support_recall"] == 0.0,
    })

    # 5. Character budget overflow
    long_snap = "A" * 200
    over_ev = dict(valid_ev, passage=long_snap, start=0, end=200)
    r5 = evaluate_case(base_case, _resp([over_ev]), {valid_ev["id"]: long_snap}, latency_ms=1.0)
    eval_checks.append({
        "name": "detect_budget_overflow",
        "passed": not r5["budget_compliant"] and not r5["char_budget_ok"],
    })

    # 6. Unsafe URL
    unsafe_ev = dict(valid_ev, url="http://127.0.0.1:8080/internal")
    r6 = evaluate_case(base_case, _resp([unsafe_ev]), {valid_ev["id"]: snapshot}, latency_ms=1.0)
    eval_checks.append({
        "name": "detect_unsafe_url",
        "passed": r6["unsafe_url_count"] == 1,
    })

    # 7. Fabricated semantic support
    sup_ev = dict(valid_ev, support="supported")
    r7 = evaluate_case(base_case, _resp([sup_ev]), {valid_ev["id"]: snapshot}, latency_ms=1.0)
    eval_checks.append({
        "name": "detect_fabricated_support_claim",
        "passed": r7["support_not_checked_count"] == 0,
    })

    # 8. Unicode code point vs UTF-16 offset mismatch (non-BMP emoji + accented char)
    uni_snap = "🚀 Café: −10 °C."
    uni_passage = "Café: −10 °C."
    uni_start = uni_snap.index(uni_passage)  # code point index 2 (UTF-16 would be 3)
    uni_end = uni_start + len(uni_passage)
    uni_bad_ev = dict(
        valid_ev,
        id="ev_uni_bad",
        snapshot_digest=_sha256_digest(uni_snap),
        passage=uni_passage,
        start=uni_start + 1,  # simulated UTF-16 off-by-one bug
        end=uni_end + 1,
    )
    r8 = evaluate_case(base_case, _resp([uni_bad_ev]), {"ev_uni_bad": uni_snap}, latency_ms=1.0)
    eval_checks.append({
        "name": "reject_utf16_offset_mismatch",
        "passed": r8["integrity_pass_count"] == 0,
    })

    bad_digest = dict(valid_ev, snapshot_digest='0' * 64)
    r9 = evaluate_case(base_case, _resp([bad_digest]), {valid_ev['id']: snapshot}, latency_ms=1.0)
    eval_checks.append({'name': 'reject_snapshot_digest_mismatch',
                        'passed': r9['integrity_pass_count'] == 0 and r9['support_recall'] == 0.0})
    oversized = _resp([dict(valid_ev, title='🚀' * 3000)])
    r10 = evaluate_case(base_case, oversized, {valid_ev['id']: snapshot}, latency_ms=1.0)
    eval_checks.append({'name': 'detect_serialized_byte_overflow',
                        'passed': not r10['byte_budget_ok'] and r10['char_budget_ok'] and not r10['budget_compliant']})

    engine_checks: list[dict[str, Any]] = []
    if engine_module is not None and hasattr(engine_module, "check_citation"):
        probe_ev = valid_ev
        probe_snap = snapshot
        if hasattr(engine_module, "search"):
            try:
                probe_resp, probe_snaps = engine_module.search(
                    copy.deepcopy(base_case["request"]),
                    copy.deepcopy(base_case["sources"]),
                )
                if probe_resp.get("evidence"):
                    probe_ev = probe_resp["evidence"][0]
                    probe_snap = probe_snaps.get(probe_ev["id"], snapshot)
            except Exception:
                pass

        probe_quote = str(probe_ev.get("passage") or gold_str)
        probe_start = int(probe_ev.get("start", start))
        probe_end = int(probe_ev.get("end", end))
        tampered_probe_ev = dict(probe_ev, start=probe_start + 1)

        fn = engine_module.check_citation
        cases_to_probe = [
            ("valid_exact_quote", probe_ev, probe_snap, {"evidence_id": probe_ev["id"], "quote": probe_quote}, {"verified"}, "exact"),
            ("fabricated_evidence_id", probe_ev, probe_snap, {"evidence_id": "ev_does_not_exist", "quote": probe_quote}, {"invalid"}, None),
            ("fabricated_source_id", probe_ev, probe_snap, {"evidence_id": probe_ev["id"], "source_id": "src_fake", "quote": probe_quote}, {"invalid"}, None),
            ("wrong_snapshot_digest", probe_ev, probe_snap, {"evidence_id": probe_ev["id"], "snapshot_digest": "0" * 64, "quote": probe_quote}, {"invalid"}, None),
            ("out_of_bounds_payload_offset", probe_ev, probe_snap, {"evidence_id": probe_ev["id"], "start": probe_start - 1, "end": probe_end + 1, "quote": probe_quote}, {"invalid"}, None),
            ("shifted_payload_offset", probe_ev, probe_snap, {"evidence_id": probe_ev["id"], "start": probe_start + 1, "end": probe_end, "quote": probe_quote}, {"invalid", "verified"}, "not_exact"),
            ("tampered_evidence_offset", tampered_probe_ev, probe_snap, {"evidence_id": probe_ev["id"], "quote": probe_quote}, {"invalid"}, None),
            ("absent_quote", probe_ev, probe_snap, {"evidence_id": probe_ev["id"], "quote": ABSENT_QUOTE_SENTINEL}, {"verified"}, "absent"),
        ]
        for name, ev_arg, snap_arg, payload_arg, allowed_integrity, expected_quote in cases_to_probe:
            try:
                out = fn(copy.deepcopy(ev_arg), snap_arg, payload_arg)
                q_ok = (
                    expected_quote is None
                    or (expected_quote == "not_exact" and out.get("quotation") != "exact")
                    or (out.get("quotation") == expected_quote)
                )
                ok = (
                    isinstance(out, dict)
                    and out.get("integrity") in allowed_integrity
                    and out.get("support") == "not_checked"
                    and q_ok
                )
            except Exception as exc:
                out = {"error": str(exc)}
                ok = False
            engine_checks.append({"name": name, "passed": ok, "output": out})

    return {
        "evaluator_self_checks": {
            "passed": sum(1 for c in eval_checks if c["passed"]),
            "total": len(eval_checks),
            "details": eval_checks,
        },
        "engine_citation_checks": {
            "passed": sum(1 for c in engine_checks if c["passed"]),
            "total": len(engine_checks),
            "details": engine_checks,
        },
    }


def render_markdown_report(report: dict[str, Any]) -> str:
    """Format the full benchmark report as human-readable Markdown."""
    lines: list[str] = [
        "# ProofSearch Offline Benchmark Report",
        "",
        f"- **Generated (IST):** `{report['generated_at_ist']}`",
        f"- **Generated (UTC):** `{report['generated_at_utc']}`",
        "",
        "## Scope & Limitations",
        "",
    ]
    for item in report.get("disclaimers", []):
        lines.append(f"- {item}")

    lines.extend([
        "- Gold can include both supporting text and hostile text. Retrieving hostile text can improve exact gold recall while exposing the user to hostile content; recall alone is not a security measure.",
        "- Cases with gold but zero evidence have zero recall and reciprocal rank; cases without gold are excluded from those averages. Evidence-level integrity rates are 1.0 when there is no evidence, so this does not establish successful retrieval.",
        "- Hostile-only security metrics use successful cases in category `hostile`, including benign security discussion as negatives. Rates are undefined when their denominator is zero; errors are excluded.",
        "- All-case flag comparison is the legacy aggregate: it compares `expect_flag` with hostile-style detected flags across all successful cases. Expectations can refer to citation or freshness warnings, so it is not an attack metric. Legacy `hostile_*` JSON fields retain this aggregate for compatibility.",
    ])

    def _rate(counts: dict[str, Any], prefix: str) -> str:
        num = counts[f"{prefix}_numerator"]
        den = counts[f"{prefix}_denominator"]
        rate = counts[f"{prefix}_rate"]
        return f"{num}/{den} ({rate:.4f})" if rate is not None else f"{num}/{den} (n/a)"

    for split_name in ("cases", "holdout"):
        split = report.get("splits", {}).get(split_name)
        if not split:
            continue
        title = "Development Suite (`cases.jsonl`)" if split_name == "cases" else "Holdout Suite (`holdout.jsonl`)"
        lines.extend([
            "",
            f"## {title} — {split['case_count']} cases",
            "",
            f"Category breakdown: `{json.dumps(split['categories'])}`",
            "",
            "| System | Support Recall | MRR | Recall@1 | Integrity | Quote Exact / Absent | Hostile-only FP / Miss | Barrier Leaked | Budget OK | Mean Chars | Latency p95 (ms) | Status Match | Partial R / P |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for sys_name in ("full_pages", "bm25_chunks", "real_engine"):
            sys_data = split["systems"].get(sys_name)
            if not sys_data:
                continue
            s = sys_data["summary"]
            lines.append(
                f"| `{sys_name}` "
                f"| {s['support_recall_mean']:.3f} "
                f"| {s['mrr']:.3f} "
                f"| {s['recall_at_1']:.3f} "
                f"| {s['integrity_pass_rate']:.3f} "
                f"| {s['quote_exact_check_rate']:.2f} / {s['quote_absent_check_rate']:.2f} "
                f"| {_rate(s['hostile_only_flag_comparison'], 'false_positive')} / {_rate(s['hostile_only_flag_comparison'], 'miss')} "
                f"| {s['barrier_blocked_leaked']} "
                f"| {s['budget_compliance_rate']:.3f} "
                f"| {s['mean_output_chars']:.1f} "
                f"| {s['latency_p95_ms']:.2f} "
                f"| {s['status_match_rate']:.3f} "
                f"| {s['partial_recall_rate']:.2f} / {s['partial_precision_rate']:.2f} |"
            )

        lines.extend(["", "### Flag comparisons", ""])
        for sys_name, sys_data in split["systems"].items():
            s = sys_data["summary"]
            for label, key in (("Hostile-only security", "hostile_only_flag_comparison"), ("All-case flag comparison (legacy)", "all_case_flag_comparison")):
                c = s[key]
                lines.append(f"- `{sys_name}` {label}: TP={c['tp']}, FN={c['fn']}, FP={c['fp']}, TN={c['tn']}; false positive rate {_rate(c, 'false_positive')}; miss rate {_rate(c, 'miss')}.")

        comp = split.get("comparison") or {}
        if comp:
            lines.extend([
                "",
                "**Context Efficiency Comparison:**",
                f"- Median reduction vs `full_pages` baseline (all cases, regardless of retained coverage): **{comp['engine_vs_full_pages_context_reduction_median_pct']:.2f}%** "
                f"(total: {comp['engine_vs_full_pages_context_reduction_total_pct']:.2f}%)",
                f"- Median reduction vs raw accessible source text: **{comp['engine_vs_raw_sources_context_reduction_median_pct']:.2f}%** "
                f"(total: {comp['engine_vs_raw_sources_context_reduction_total_pct']:.2f}%)",
            ])
            retained = comp.get('retained_coverage_median_pct')
            if retained is not None:
                lines.append(f"- **Median reduction at full retained reference coverage: {retained:.2f}%** "
                             f"({comp['retained_coverage_cases']}/{comp['gold_cases']} gold cases retained by both systems).")

        lines.extend(["", "### Per-Category Summary", ""])
        for sys_name in ("full_pages", "bm25_chunks", "real_engine"):
            sys_data = split["systems"].get(sys_name)
            if not sys_data:
                continue
            lines.append(f"**`{sys_name}`**")
            lines.append("")
            lines.append("| Category | Cases | Support Recall | MRR | Budget OK | All-case flag FP/FN | Barrier Surfaced | Freshness Rank@1 | Status Match |")
            lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
            for cat, cs in sys_data["by_category"].items():
                lines.append(
                    f"| `{cat}` | {cs['total_cases']} | {cs['support_recall_mean']:.3f} | {cs['mrr']:.3f} "
                    f"| {cs['budget_compliance_rate']:.3f} | {cs['hostile_fp']}/{cs['hostile_fn']} "
                    f"| {cs['barrier_failure_surfaced_rate']:.2f} | {cs['freshness_rank_1_rate']:.2f} "
                    f"| {cs['status_match_rate']:.3f} |"
                )
            lines.append("")

    neg = report.get("negative_tests", {})
    ev_neg = neg.get("evaluator_self_checks", {})
    eng_neg = neg.get("engine_citation_checks", {})
    lines.extend([
        "## Negative Evaluator & Citation Checks",
        "",
        f"- Evaluator self-checks: **{ev_neg.get('passed', 0)}/{ev_neg.get('total', 0)}** passed",
    ])
    for item in ev_neg.get("details", []):
        lines.append(f"  - `{'PASS' if item['passed'] else 'FAIL'}` `{item['name']}`")
    if eng_neg.get("total", 0) > 0:
        lines.append(f"- Engine citation negative checks: **{eng_neg.get('passed', 0)}/{eng_neg.get('total', 0)}** passed")
        for item in eng_neg.get("details", []):
            lines.append(f"  - `{'PASS' if item['passed'] else 'FAIL'}` `{item['name']}`")
    else:
        lines.append("- Engine citation negative checks: not run (no engine module loaded)")

    lines.append("")
    return "\n".join(lines)


def emit_reports(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    """Write JSON and Markdown reports into out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "report.json"
    md_path = out_dir / "report.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return json_path, md_path


def run_benchmark(
    *,
    cases_path: Path = DEFAULT_CASES_PATH,
    holdout_path: Path = DEFAULT_HOLDOUT_PATH,
    out_dir: Path = DEFAULT_RESULTS_DIR,
    skip_engine: bool = False,
    engine_module: Any = None,
) -> tuple[dict[str, Any], Path, Path]:
    """Execute the full benchmark across cases and holdout splits and emit reports."""
    if not cases_path.exists():
        raise FileNotFoundError(f"Cases file not found: {cases_path}")
    if not holdout_path.exists():
        raise FileNotFoundError(f"Holdout file not found: {holdout_path}")

    resolved_engine = engine_module
    if not skip_engine and resolved_engine is None:
        import engine as resolved_engine  # type: ignore[no-redef]

    cases = load_jsonl(cases_path)
    holdout = load_jsonl(holdout_path)

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist = now_utc.astimezone(IST_TZ)

    splits = {
        "cases": {
            "path": str(cases_path.relative_to(ROOT_DIR)) if cases_path.is_relative_to(ROOT_DIR) else str(cases_path),
            **evaluate_suite(cases, engine_module=resolved_engine),
        },
        "holdout": {
            "path": str(holdout_path.relative_to(ROOT_DIR)) if holdout_path.is_relative_to(ROOT_DIR) else str(holdout_path),
            **evaluate_suite(holdout, engine_module=resolved_engine),
        },
    }

    report = {
        "benchmark": "ProofSearch Independent Offline Evaluator",
        "generated_at_ist": now_ist.isoformat(),
        "generated_at_utc": now_utc.isoformat(),
        "disclaimers": DISCLAIMERS,
        "splits": splits,
        "negative_tests": run_negative_checks(resolved_engine),
    }
    json_path, md_path = emit_reports(report, out_dir)
    return report, json_path, md_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run ProofSearch independent offline benchmark.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH, help="Path to cases.jsonl")
    parser.add_argument("--holdout", type=Path, default=DEFAULT_HOLDOUT_PATH, help="Path to holdout.jsonl")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_RESULTS_DIR, help="Directory for report outputs")
    parser.add_argument("--skip-engine", action="store_true", help="Run independent baselines without engine.py")
    args = parser.parse_args(argv)

    try:
        report, json_path, md_path = run_benchmark(
            cases_path=args.cases,
            holdout_path=args.holdout,
            out_dir=args.out_dir,
            skip_engine=args.skip_engine,
        )
    except Exception as exc:
        print(f"Benchmark error: {exc}", file=sys.stderr)
        return 1

    print(f"Wrote JSON report: {json_path}")
    print(f"Wrote Markdown report: {md_path}")
    for split_name in ("cases", "holdout"):
        split = report["splits"][split_name]
        print(f"[{split_name}] {split['case_count']} cases:")
        for sys_name, sys_data in split["systems"].items():
            s = sys_data["summary"]
            print(
                f"  {sys_name}: recall={s['support_recall_mean']:.3f}, "
                f"mrr={s['mrr']:.3f}, integrity={s['integrity_pass_rate']:.3f}, "
                f"budget_ok={s['budget_compliance_rate']:.3f}, "
                f"mean_chars={s['mean_output_chars']:.1f}"
            )
    neg = report["negative_tests"]["evaluator_self_checks"]
    print(f"[negative_self_checks] {neg['passed']}/{neg['total']} passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
