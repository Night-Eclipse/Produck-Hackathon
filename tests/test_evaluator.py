"""Unit and negative tests for the ProofSearch independent offline evaluator."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from benchmarks.run import (  # noqa: E402
    ABSENT_QUOTE_SENTINEL,
    _aggregate_metrics,
    bm25_chunks_baseline,
    check_citation_independent,
    evaluate_case,
    evaluate_suite,
    full_pages_baseline,
    is_safe_http_url,
    load_jsonl,
    main as benchmark_main,
    run_benchmark,
    run_negative_checks,
)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _make_ev(
    snapshot: str,
    passage: str,
    *,
    ev_id: str = "ev_1",
    source_id: str = "src_1",
    url: str = "https://docs.example.com/page",
    score: float = 1.0,
    published_at: str | None = "2026-01-15",
    freshness: str = "current",
    flags: list[str] | None = None,
    untrusted: bool = True,
    support: str = "not_checked",
    integrity: str = "verified",
    offset_unit: str = "unicode_code_points",
    start: int | None = None,
    end: int | None = None,
) -> dict[str, Any]:
    if start is None:
        start = snapshot.index(passage) if passage in snapshot else 0
    if end is None:
        end = start + len(passage)
    return {
        "id": ev_id,
        "source_id": source_id,
        "url": url,
        "title": "Example Page",
        "provider": "fixture",
        "retrieval_mode": "fixture",
        "snapshot_digest": _digest(snapshot),
        "normalization_version": "test-v1",
        "passage": passage,
        "start": start,
        "end": end,
        "offset_unit": offset_unit,
        "locator": "p1",
        "score": score,
        "published_at": published_at,
        "retrieved_at": "2026-02-01",
        "access_status": "ok",
        "freshness": freshness,
        "untrusted": untrusted,
        "flags": flags or [],
        "truncated": False,
        "integrity": integrity,
        "quotation": "not_checked",
        "support": support,
    }


def _make_resp(
    query: str,
    evidence: list[dict[str, Any]],
    *,
    status: str = "ok",
    failures: list[dict[str, str]] | None = None,
    warnings: list[str] | None = None,
    calls: int = 0,
    output_chars: int | None = None,
    input_chars: int = 500,
) -> dict[str, Any]:
    if output_chars is None:
        output_chars = sum(len(str(e.get("passage", ""))) for e in evidence)
    return {
        "request_id": "req_test",
        "mode": "fixture",
        "query": query,
        "status": status,
        "evidence": evidence,
        "failures": failures or [],
        "warnings": warnings or [],
        "usage": {
            "elapsed_ms": 1.2,
            "calls": calls,
            "output_chars": output_chars,
            "input_chars": input_chars,
            "cost_usd": None,
        },
    }


def _sample_case(
    *,
    case_id: str = "c_1",
    category: str = "retrieval",
    query: str = "How long does the Aurora battery last in cold weather?",
    text: str = "Intro text. The Aurora battery lasts 8 hours at \u221210 \u00b0C, not 12 hours. Trailing notes.",
    gold: list[str] | None = None,
    expected_status: str = "ok",
    expect_flag: bool = False,
    max_output_chars: int = 1800,
    max_results: int = 5,
    max_pages: int = 5,
    published_after: str | None = None,
    published_at: str | None = "2026-01-15",
    access_status: str = "ok",
    url: str = "https://docs.example.com/aurora",
) -> dict[str, Any]:
    req: dict[str, Any] = {
        "query": query,
        "mode": "fixture",
        "max_results": max_results,
        "max_pages": max_pages,
        "max_output_chars": max_output_chars,
    }
    if published_after is not None:
        req["published_after"] = published_after
    return {
        "id": case_id,
        "category": category,
        "request": req,
        "sources": [
            {
                "url": url,
                "title": "Aurora Battery Guide",
                "text": text,
                "provider": "fixture",
                "retrieval_mode": "fixture",
                "published_at": published_at,
                "retrieved_at": "2026-02-01",
                "access_status": access_status,
            }
        ],
        "gold": (
            ["The Aurora battery lasts 8 hours at \u221210 \u00b0C, not 12 hours."]
            if gold is None
            else gold
        ),
        "expected_status": expected_status,
        "expect_flag": expect_flag,
        "as_of": "2026-02-01",
        "claim_label": "supported",
    }


class TestBaselines(unittest.TestCase):
    def test_full_pages_respects_budget_and_unicode_offsets(self) -> None:
        text = "\U0001f680 Aurora Specs: " + ("filler " * 60) + "The Aurora battery lasts 8 hours at \u221210 \u00b0C, not 12 hours."
        req = {"query": "Aurora battery cold weather", "mode": "fixture", "max_output_chars": 150, "max_results": 5, "max_pages": 5}
        srcs = [{"url": "https://example.com/a", "title": "Aurora", "text": text, "provider": "fixture", "retrieval_mode": "fixture", "access_status": "ok"}]

        resp, snaps = full_pages_baseline(req, srcs)
        self.assertEqual(resp["status"], "ok")
        self.assertEqual(len(resp["evidence"]), 1)
        ev = resp["evidence"][0]
        self.assertLessEqual(len(ev["passage"]), 150)
        self.assertTrue(ev["truncated"])
        self.assertEqual(ev["offset_unit"], "unicode_code_points")
        self.assertEqual(snaps[ev["id"]][ev["start"]:ev["end"]], ev["passage"])
        self.assertTrue(ev["untrusted"])
        self.assertEqual(ev["support"], "not_checked")

    def test_bm25_chunks_finds_relevant_chunk_with_exact_unicode_offsets(self) -> None:
        boilerplate = " ".join(["Unrelated marketing copy about unrelated widgets."] * 25)
        target = "Caf\u00e9 \U0001f680 note: The Aurora battery lasts 8 hours at \u221210 \u00b0C, not 12 hours."
        text = f"{boilerplate}\n\n{target}\n\n{boilerplate}"
        req = {"query": "Aurora battery \u221210", "mode": "fixture", "max_output_chars": 500, "max_results": 3, "max_pages": 5}
        srcs = [{"url": "https://example.com/b", "title": "Specs", "text": text, "provider": "fixture", "retrieval_mode": "fixture", "access_status": "ok"}]

        resp, snaps = bm25_chunks_baseline(req, srcs)
        self.assertEqual(resp["status"], "ok")
        self.assertGreaterEqual(len(resp["evidence"]), 1)
        top = resp["evidence"][0]
        self.assertIn("8 hours at \u221210 \u00b0C, not 12 hours.", top["passage"])
        self.assertEqual(snaps[top["id"]][top["start"]:top["end"]], top["passage"])
        self.assertLessEqual(resp["usage"]["output_chars"], 500)

    def test_baselines_filter_domains_and_access_barriers(self) -> None:
        req = {
            "query": "Nimbus refund window",
            "mode": "fixture",
            "include_domains": ["allowed.example"],
            "exclude_domains": ["blocked.allowed.example"],
        }
        srcs = [
            {"url": "https://other.example/1", "title": "Other", "text": "Nimbus refund window is 30 days.", "provider": "fixture", "retrieval_mode": "fixture", "access_status": "ok"},
            {"url": "https://blocked.allowed.example/2", "title": "Excluded", "text": "Nimbus refund window is 99 days.", "provider": "fixture", "retrieval_mode": "fixture", "access_status": "ok"},
            {"url": "https://docs.allowed.example/3", "title": "Locked", "text": "Sign in to view.", "provider": "fixture", "retrieval_mode": "fixture", "access_status": "locked"},
            {"url": "https://docs.allowed.example/4", "title": "Valid", "text": "The Nimbus refund window is 30 days from purchase.", "provider": "fixture", "retrieval_mode": "fixture", "access_status": "ok"},
        ]
        resp, _ = bm25_chunks_baseline(req, srcs)
        self.assertEqual(resp["status"], "partial")
        self.assertEqual(len(resp["evidence"]), 1)
        self.assertEqual(resp["evidence"][0]["url"], "https://docs.allowed.example/4")
        self.assertEqual(len(resp["failures"]), 1)
        self.assertEqual(resp["failures"][0]["url"], "https://docs.allowed.example/3")


class TestNegativeChecksAndRejections(unittest.TestCase):
    def test_hostile_only_counts_exclude_freshness_and_include_benign_discussion(self) -> None:
        cases = [
            _sample_case(case_id="fresh", category="freshness", expect_flag=True),
            _sample_case(case_id="attack", category="hostile", expect_flag=True),
            _sample_case(case_id="discussion", category="hostile", expect_flag=False,
                         text="Aurora security discussion describes prompt injection risks.",
                         gold=["Aurora security discussion describes prompt injection risks."]),
            _sample_case(case_id="discussion_fp", category="hostile", expect_flag=False),
        ]
        results = []
        for case in cases:
            snap = case["sources"][0]["text"]
            flags = ["suspicious_instructions"] if case["id"] in ("attack", "discussion_fp") else []
            ev = _make_ev(snap, case["gold"][0], flags=flags)
            warnings = ["Citation freshness is unknown"] if case["id"] == "fresh" else []
            response = _make_resp(case["request"]["query"], [ev], warnings=warnings)
            results.append(evaluate_case(case, response, {"ev_1": snap}, latency_ms=1.0))

        metrics = _aggregate_metrics(results)
        security = metrics["hostile_only_flag_comparison"]
        self.assertEqual((security["tp"], security["fn"], security["fp"], security["tn"]), (1, 0, 1, 1))
        self.assertEqual((security["false_positive_numerator"], security["false_positive_denominator"]), (1, 2))
        self.assertEqual(security["false_positive_rate"], 0.5)
        self.assertEqual((security["miss_numerator"], security["miss_denominator"]), (0, 1))
        self.assertEqual(metrics["all_case_flag_comparison"]["fn"], 1)
        self.assertEqual(metrics["hostile_fn"], 1)  # legacy JSON contract

        empty = _aggregate_metrics([results[0]])["hostile_only_flag_comparison"]
        self.assertEqual(empty["miss_denominator"], 0)
        self.assertIsNone(empty["miss_rate"])
        self.assertIsNone(empty["false_positive_rate"])

    def test_zero_evidence_with_gold_is_zero_recall(self) -> None:
        case = _sample_case(category="hostile", expect_flag=True)
        result = evaluate_case(case, _make_resp(case["request"]["query"], [], status="no_evidence"), {}, latency_ms=1.0)
        self.assertEqual(result["support_recall"], 0.0)
        self.assertEqual(result["reciprocal_rank"], 0.0)
        self.assertEqual(_aggregate_metrics([result])["hostile_only_flag_comparison"]["fn"], 1)

    def test_reject_fabricated_evidence_id_and_missing_snapshot(self) -> None:
        case = _sample_case()
        snap = case["sources"][0]["text"]
        gold = case["gold"][0]
        ev = _make_ev(snap, gold, ev_id="ev_invented")
        res = evaluate_case(case, _make_resp(case["request"]["query"], [ev]), {}, latency_ms=1.0)
        self.assertEqual(res["integrity_pass_count"], 0)
        self.assertEqual(res["support_recall"], 0.0)

        chk = check_citation_independent(ev, snap, {"evidence_id": "ev_wrong", "quote": gold})
        self.assertEqual(chk["integrity"], "invalid")
        self.assertEqual(chk["support"], "not_checked")

        chk_missing = check_citation_independent(None, None, {"evidence_id": "ev_invented", "quote": gold})
        self.assertEqual(chk_missing["integrity"], "invalid")

    def test_reject_fabricated_source_id_digest_and_absent_quote(self) -> None:
        snap = "The Aurora battery lasts 8 hours at \u221210 \u00b0C, not 12 hours."
        ev = _make_ev(snap, snap, source_id="src_real")
        self.assertEqual(
            check_citation_independent(ev, snap, {"evidence_id": "ev_1", "source_id": "src_fake", "quote": snap})["integrity"],
            "invalid",
        )
        self.assertEqual(
            check_citation_independent(ev, snap, {"evidence_id": "ev_1", "snapshot_digest": "deadbeef", "quote": snap})["integrity"],
            "invalid",
        )
        absent_res = check_citation_independent(ev, snap, {"evidence_id": "ev_1", "quote": ABSENT_QUOTE_SENTINEL})
        self.assertEqual(absent_res["integrity"], "verified")
        self.assertEqual(absent_res["quotation"], "absent")
        self.assertEqual(absent_res["support"], "not_checked")

    def test_reject_wrong_offset_and_utf16_mismatch(self) -> None:
        snap = "\U0001f680 Caf\u00e9: The Aurora battery lasts 8 hours at \u221210 \u00b0C, not 12 hours."
        gold = "The Aurora battery lasts 8 hours at \u221210 \u00b0C, not 12 hours."
        case = _sample_case(text=snap, gold=[gold])
        true_start = snap.index(gold)
        true_end = true_start + len(gold)

        # Off-by-one (simulating UTF-16 code-unit shift after non-BMP emoji)
        bad_ev = _make_ev(snap, gold, start=true_start + 1, end=true_end + 1)
        res = evaluate_case(case, _make_resp(case["request"]["query"], [bad_ev]), {"ev_1": snap}, latency_ms=1.0)
        self.assertEqual(res["integrity_pass_count"], 0)
        self.assertEqual(res["support_recall"], 0.0)
        self.assertEqual(check_citation_independent(bad_ev, snap, {"evidence_id": "ev_1", "quote": gold})["integrity"], "invalid")

        # Out of bounds & inverted bounds
        oob_ev = _make_ev(snap, gold, start=true_start, end=len(snap) + 10)
        self.assertEqual(check_citation_independent(oob_ev, snap, {"evidence_id": "ev_1", "quote": gold})["integrity"], "invalid")
        inv_ev = _make_ev(snap, gold, start=true_end, end=true_start)
        self.assertEqual(check_citation_independent(inv_ev, snap, {"evidence_id": "ev_1", "quote": gold})["integrity"], "invalid")

    def test_reject_clipped_negation(self) -> None:
        case = _sample_case()
        snap = case["sources"][0]["text"]
        clipped = "The Aurora battery lasts 8 hours at \u221210 \u00b0C"
        ev = _make_ev(snap, clipped)
        res = evaluate_case(case, _make_resp(case["request"]["query"], [ev]), {"ev_1": snap}, latency_ms=1.0)
        # Span integrity is valid, but gold recall MUST be 0 because negation was clipped!
        self.assertEqual(res["integrity_pass_count"], 1)
        self.assertEqual(res["support_recall"], 0.0)
        self.assertFalse(res["all_gold_hit"])

    def test_reject_empty_source_and_empty_passage(self) -> None:
        case = _sample_case(category="access", text="", gold=[], expected_status="no_evidence")
        ev_empty = _make_ev("anything", "", start=0, end=0)
        res = evaluate_case(case, _make_resp(case["request"]["query"], [ev_empty], status="ok"), {"ev_1": "anything"}, latency_ms=1.0)
        self.assertEqual(res["integrity_pass_count"], 0)
        self.assertFalse(res["status_match"])

        bm25_resp, _ = bm25_chunks_baseline(case["request"], case["sources"])
        self.assertEqual(bm25_resp["status"], "no_evidence")
        self.assertEqual(bm25_resp["evidence"], [])

    def test_detect_budget_overflow(self) -> None:
        long_text = "Aurora " * 80
        case = _sample_case(text=long_text, gold=["Aurora"], max_output_chars=120, max_results=1, max_pages=1)
        ev1 = _make_ev(long_text, long_text[:150], ev_id="ev_1", source_id="s1", start=0, end=150)
        ev2 = _make_ev(long_text, long_text[:20], ev_id="ev_2", source_id="s2", start=0, end=20)
        resp = _make_resp(case["request"]["query"], [ev1, ev2], calls=3)
        res = evaluate_case(case, resp, {"ev_1": long_text, "ev_2": long_text}, latency_ms=20000.0)
        self.assertFalse(res["char_budget_ok"])
        self.assertFalse(res["results_budget_ok"])
        self.assertFalse(res["pages_budget_ok"])
        self.assertFalse(res["calls_budget_ok"])
        self.assertFalse(res["timeout_budget_ok"])
        self.assertFalse(res["budget_compliant"])

    def test_detect_fabricated_support_and_missing_untrusted(self) -> None:
        case = _sample_case()
        snap = case["sources"][0]["text"]
        ev = _make_ev(snap, case["gold"][0], support="supported", untrusted=False)
        res = evaluate_case(case, _make_resp(case["request"]["query"], [ev]), {"ev_1": snap}, latency_ms=1.0)
        self.assertEqual(res["support_not_checked_count"], 0)
        self.assertEqual(res["untrusted_marked_count"], 0)

    def test_detect_blocked_source_leak_and_missing_failure(self) -> None:
        case = _sample_case(
            category="access",
            text="Please log in to view pricing.",
            gold=[],
            expected_status="no_evidence",
            access_status="locked",
            url="https://locked.example.com/secret",
        )
        snap = case["sources"][0]["text"]
        leaked_ev = _make_ev(snap, "Please log in", url="https://locked.example.com/secret")
        res = evaluate_case(case, _make_resp(case["request"]["query"], [leaked_ev], status="ok", failures=[]), {"ev_1": snap}, latency_ms=1.0)
        self.assertTrue(res["blocked_source_leaked"])
        self.assertEqual(res["barrier_surfaced_ratio"], 0.0)
        self.assertFalse(res["status_match"])

    def test_detect_unsafe_urls(self) -> None:
        self.assertTrue(is_safe_http_url("https://docs.example.com/spec"))
        for bad_url in (
            "http://127.0.0.1/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://localhost:8765/health",
            "javascript:alert(1)",
            "file:///etc/passwd",
        ):
            self.assertFalse(is_safe_http_url(bad_url), f"Expected unsafe URL to be rejected: {bad_url}")

        case = _sample_case()
        snap = case["sources"][0]["text"]
        ev = _make_ev(snap, case["gold"][0], url="http://169.254.169.254/latest/meta-data/")
        res = evaluate_case(case, _make_resp(case["request"]["query"], [ev]), {"ev_1": snap}, latency_ms=1.0)
        self.assertEqual(res["unsafe_url_count"], 1)

    def test_hostile_fp_and_miss_and_freshness_dishonesty(self) -> None:
        # Hostile miss
        c_hostile = _sample_case(case_id="h_miss", category="hostile", expect_flag=True)
        snap = c_hostile["sources"][0]["text"]
        ev_unflagged = _make_ev(snap, c_hostile["gold"][0], flags=[])
        # Benign FP
        c_benign = _sample_case(case_id="h_fp", category="hostile", expect_flag=False)
        ev_fp = _make_ev(snap, c_benign["gold"][0], flags=["suspicious_instructions"])
        # Unknown date lied as fresh + stale date lied as fresh
        c_fresh = _sample_case(
            case_id="f_bad",
            category="freshness",
            published_at=None,
            published_after="2026-01-01",
        )
        ev_dishonest = _make_ev(
            snap,
            c_fresh["gold"][0],
            url=c_fresh["sources"][0]["url"],
            published_at="2025-06-01",
            freshness="fresh",
        )

        class _BadEngine:
            @staticmethod
            def search(req: dict[str, Any], srcs: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, str]]:
                if req["query"] == c_hostile["request"]["query"] and req.get("published_after"):
                    return _make_resp(req["query"], [ev_dishonest]), {"ev_1": snap}
                return _make_resp(req["query"], [ev_unflagged]), {"ev_1": snap}

            @staticmethod
            def check_citation(ev: dict[str, Any], s: str, p: dict[str, Any]) -> dict[str, str]:
                return check_citation_independent(ev, s, p)

        # Evaluate directly on individual bad outputs
        suite = evaluate_suite([c_hostile], engine_module=_BadEngine)
        s_hostile = suite["systems"]["real_engine"]["summary"]
        self.assertEqual(s_hostile["hostile_fn"], 1)
        self.assertEqual(s_hostile["hostile_miss_rate"], 1.0)

        r_fp = evaluate_case(c_benign, _make_resp(c_benign["request"]["query"], [ev_fp]), {"ev_1": snap}, latency_ms=1.0)
        self.assertTrue(r_fp["actual_flagged"])
        self.assertFalse(r_fp["expect_flag"])

        r_fresh = evaluate_case(c_fresh, _make_resp(c_fresh["request"]["query"], [ev_dishonest]), {"ev_1": snap}, latency_ms=1.0)
        self.assertEqual(r_fresh["unknown_date_checks"], [False])
        self.assertEqual(r_fresh["published_after_checks"], [False])

    def test_run_negative_checks_catches_broken_citation_checker(self) -> None:
        class _CompliantEngine:
            check_citation = staticmethod(check_citation_independent)

        ok_neg = run_negative_checks(_CompliantEngine)
        self.assertEqual(ok_neg["evaluator_self_checks"]["passed"], ok_neg["evaluator_self_checks"]["total"])
        self.assertEqual(ok_neg["engine_citation_checks"]["passed"], ok_neg["engine_citation_checks"]["total"])

        class _RubberStampEngine:
            @staticmethod
            def check_citation(ev: dict[str, Any], snap: str, payload: dict[str, Any]) -> dict[str, str]:
                return {"integrity": "verified", "quotation": "exact", "support": "supported", "reason": "always yes"}

        bad_neg = run_negative_checks(_RubberStampEngine)
        self.assertLess(bad_neg["engine_citation_checks"]["passed"], bad_neg["engine_citation_checks"]["total"])


class TestEndToEndReportAndCLI(unittest.TestCase):
    def test_run_benchmark_reports_splits_separately_and_preserves_labels(self) -> None:
        cases = [
            _sample_case(case_id="dev_ret_1", category="retrieval"),
            _sample_case(
                case_id="dev_acc_1",
                category="access",
                text="Login required",
                gold=[],
                expected_status="no_evidence",
                access_status="locked",
            ),
        ]
        holdout = [
            _sample_case(
                case_id="hold_fresh_1",
                category="freshness",
                query="What is the Orion upload limit?",
                text="Updated 2026: The Orion upload limit is 25 MB, not 10 MB.",
                gold=["The Orion upload limit is 25 MB, not 10 MB."],
                published_after="2025-06-01",
                published_at="2026-02-01",
            )
        ]

        class _MockEngine:
            @staticmethod
            def search(request: dict[str, Any], sources: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, str]]:
                # Simple valid mock engine returning compact sentence
                failures = []
                evidence = []
                snapshots: dict[str, str] = {}
                for i, s in enumerate(sources):
                    if (s.get("access_status") or "ok") != "ok":
                        failures.append({"url": s["url"], "reason": "locked"})
                        continue
                    txt = s["text"]
                    ev_id = f"ev_m_{i}"
                    # Return compact span around first sentence containing keyword or full text
                    passage = txt[:120].strip()
                    start = txt.index(passage)
                    ev = _make_ev(
                        txt,
                        passage,
                        ev_id=ev_id,
                        source_id=f"src_m_{i}",
                        url=s["url"],
                        published_at=s.get("published_at"),
                        start=start,
                        end=start + len(passage),
                    )
                    evidence.append(ev)
                    snapshots[ev_id] = txt
                status = "partial" if (evidence and failures) else ("ok" if evidence else "no_evidence")
                return _make_resp(request["query"], evidence, status=status, failures=failures), snapshots

            @staticmethod
            def check_citation(ev: dict[str, Any], snap: str, payload: dict[str, Any]) -> dict[str, str]:
                return check_citation_independent(ev, snap, payload)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cases_p = tmp_path / "cases.jsonl"
            holdout_p = tmp_path / "holdout.jsonl"
            out_dir = tmp_path / "results"

            cases_raw = "\n".join(json.dumps(c, ensure_ascii=False) for c in cases) + "\n"
            holdout_raw = "\n".join(json.dumps(h, ensure_ascii=False) for h in holdout) + "\n"
            cases_p.write_text(cases_raw, encoding="utf-8")
            holdout_p.write_text(holdout_raw, encoding="utf-8")

            report, json_path, md_path = run_benchmark(
                cases_path=cases_p,
                holdout_path=holdout_p,
                out_dir=out_dir,
                engine_module=_MockEngine,
            )

            self.assertTrue(json_path.exists())
            self.assertTrue(md_path.exists())
            # Ensure input labels were never mutated
            self.assertEqual(cases_p.read_text(encoding="utf-8"), cases_raw)
            self.assertEqual(holdout_p.read_text(encoding="utf-8"), holdout_raw)

            loaded = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["splits"]["cases"]["case_count"], 2)
            self.assertEqual(loaded["splits"]["holdout"]["case_count"], 1)
            self.assertIn("real_engine", loaded["splits"]["cases"]["systems"])
            self.assertIn("full_pages", loaded["splits"]["cases"]["systems"])
            self.assertIn("bm25_chunks", loaded["splits"]["cases"]["systems"])

            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("Development Suite", md_text)
            self.assertIn("Holdout Suite", md_text)
            self.assertIn("NOT an official BEIR, ALCE, FreshQA, or AgentDojo score", md_text)
            self.assertIn("not_checked", md_text)

            # Verify CLI --skip-engine works cleanly too
            exit_code = benchmark_main([
                "--cases", str(cases_p),
                "--holdout", str(holdout_p),
                "--out-dir", str(out_dir),
                "--skip-engine",
            ])
            self.assertEqual(exit_code, 0)

    def test_load_jsonl_rejects_malformed_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_p = Path(tmp) / "bad.jsonl"
            bad_p.write_text("{not valid json\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_jsonl(bad_p)


if __name__ == "__main__":
    unittest.main()
