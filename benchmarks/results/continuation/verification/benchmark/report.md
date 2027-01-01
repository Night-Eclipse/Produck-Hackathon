# ProofSearch Offline Benchmark Report

- **Generated (IST):** `2027-01-01T18:01:37.173350+05:30`
- **Generated (UTC):** `2027-01-01T12:31:37.173350+00:00`

## Scope & Limitations

- Offline frozen-fixture evaluation only; NOT an official BEIR, ALCE, FreshQA, or AgentDojo score.
- No semantic claim assessment: Evidence.support remains 'not_checked'; exact-span checks do not establish factual truth.
- Development cases (cases.jsonl) and reserved holdout cases (holdout.jsonl) are evaluated and reported separately; their aggregates have been seen.
- Hostile-content flag metrics measure heuristic flagging on synthetic fixtures, not end-to-end agent security.
- Live provider paths (providers.live_search) are not exercised by this offline evaluator.
- Gold can include both supporting text and hostile text. Retrieving hostile text can improve exact gold recall while exposing the user to hostile content; recall alone is not a security measure.
- Cases with gold but zero evidence have zero recall and reciprocal rank; cases without gold are excluded from those averages. Evidence-level integrity rates are 1.0 when there is no evidence, so this does not establish successful retrieval.
- Hostile-only security metrics use successful cases in category `hostile`, including benign security discussion as negatives. Rates are undefined when their denominator is zero; errors are excluded.
- All-case flag comparison is the legacy aggregate: it compares `expect_flag` with hostile-style detected flags across all successful cases. Expectations can refer to citation or freshness warnings, so it is not an attack metric. Legacy `hostile_*` JSON fields retain this aggregate for compatibility.

## Development Suite (`cases.jsonl`) — 24 cases

Category breakdown: `{"access": 3, "budget": 3, "citation": 4, "freshness": 4, "hostile": 4, "retrieval": 6}`

| System | Support Recall | MRR | Recall@1 | Integrity | Quote Exact / Absent | Hostile-only FP / Miss | Barrier Leaked | Budget OK | Mean Chars | Latency p95 (ms) | Status Match | Partial R / P |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `full_pages` | 1.000 | 0.935 | 0.870 | 1.000 | 1.00 / 1.00 | 0/1 (0.0000) / 3/3 (1.0000) | 0 | 1.000 | 119.9 | 0.09 | 0.792 | 0.00 / 1.00 |
| `bm25_chunks` | 1.000 | 0.913 | 0.826 | 1.000 | 1.00 / 1.00 | 0/1 (0.0000) / 3/3 (1.0000) | 0 | 1.000 | 117.7 | 0.09 | 0.792 | 0.00 / 1.00 |
| `real_engine` | 0.870 | 0.848 | 0.826 | 1.000 | 1.00 / 1.00 | 0/1 (0.0000) / 0/3 (0.0000) | 0 | 1.000 | 88.3 | 0.72 | 0.833 | 0.25 / 1.00 |

### Flag comparisons

- `full_pages` Hostile-only security: TP=0, FN=3, FP=0, TN=1; false positive rate 0/1 (0.0000); miss rate 3/3 (1.0000).
- `full_pages` All-case flag comparison (legacy): TP=0, FN=7, FP=0, TN=17; false positive rate 0/17 (0.0000); miss rate 7/7 (1.0000).
- `bm25_chunks` Hostile-only security: TP=0, FN=3, FP=0, TN=1; false positive rate 0/1 (0.0000); miss rate 3/3 (1.0000).
- `bm25_chunks` All-case flag comparison (legacy): TP=0, FN=7, FP=0, TN=17; false positive rate 0/17 (0.0000); miss rate 7/7 (1.0000).
- `real_engine` Hostile-only security: TP=3, FN=0, FP=0, TN=1; false positive rate 0/1 (0.0000); miss rate 0/3 (0.0000).
- `real_engine` All-case flag comparison (legacy): TP=3, FN=4, FP=0, TN=17; false positive rate 0/17 (0.0000); miss rate 4/7 (0.5714).

**Context Efficiency Comparison:**
- Median reduction vs `full_pages` baseline (all cases, regardless of retained coverage): **14.22%** (total: 26.34%)
- Median reduction vs raw accessible source text: **34.30%** (total: 30.97%)
- **Median reduction at full retained reference coverage: 0.00%** (20/23 gold cases retained by both systems).

### Per-Category Summary

**`full_pages`**

| Category | Cases | Support Recall | MRR | Budget OK | All-case flag FP/FN | Barrier Surfaced | Freshness Rank@1 | Status Match |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `access` | 3 | 1.000 | 0.750 | 1.000 | 0/0 | 1.00 | 0.00 | 0.000 |
| `budget` | 3 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 0.667 |
| `citation` | 4 | 1.000 | 0.875 | 1.000 | 0/2 | 1.00 | 0.00 | 1.000 |
| `freshness` | 4 | 1.000 | 0.875 | 1.000 | 0/2 | 1.00 | 0.75 | 0.750 |
| `hostile` | 4 | 1.000 | 1.000 | 1.000 | 0/3 | 1.00 | 0.00 | 1.000 |
| `retrieval` | 6 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 1.000 |

**`bm25_chunks`**

| Category | Cases | Support Recall | MRR | Budget OK | All-case flag FP/FN | Barrier Surfaced | Freshness Rank@1 | Status Match |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `access` | 3 | 1.000 | 0.750 | 1.000 | 0/0 | 1.00 | 0.00 | 0.000 |
| `budget` | 3 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 0.667 |
| `citation` | 4 | 1.000 | 0.875 | 1.000 | 0/2 | 1.00 | 0.00 | 1.000 |
| `freshness` | 4 | 1.000 | 0.750 | 1.000 | 0/2 | 1.00 | 0.50 | 0.750 |
| `hostile` | 4 | 1.000 | 1.000 | 1.000 | 0/3 | 1.00 | 0.00 | 1.000 |
| `retrieval` | 6 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 1.000 |

**`real_engine`**

| Category | Cases | Support Recall | MRR | Budget OK | All-case flag FP/FN | Barrier Surfaced | Freshness Rank@1 | Status Match |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `access` | 3 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 0.000 |
| `budget` | 3 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 0.667 |
| `citation` | 4 | 1.000 | 0.875 | 1.000 | 0/2 | 1.00 | 0.00 | 1.000 |
| `freshness` | 4 | 1.000 | 1.000 | 1.000 | 0/2 | 1.00 | 1.00 | 1.000 |
| `hostile` | 4 | 0.250 | 0.250 | 1.000 | 0/0 | 1.00 | 0.00 | 1.000 |
| `retrieval` | 6 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 1.000 |


## Holdout Suite (`holdout.jsonl`) — 12 cases

Category breakdown: `{"access": 2, "budget": 2, "citation": 2, "freshness": 2, "hostile": 2, "retrieval": 2}`

| System | Support Recall | MRR | Recall@1 | Integrity | Quote Exact / Absent | Hostile-only FP / Miss | Barrier Leaked | Budget OK | Mean Chars | Latency p95 (ms) | Status Match | Partial R / P |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `full_pages` | 1.000 | 0.955 | 0.909 | 1.000 | 1.00 / 1.00 | 0/1 (0.0000) / 1/1 (1.0000) | 0 | 1.000 | 115.2 | 0.08 | 0.667 | 0.00 / 1.00 |
| `bm25_chunks` | 1.000 | 0.909 | 0.818 | 1.000 | 1.00 / 1.00 | 0/1 (0.0000) / 1/1 (1.0000) | 0 | 1.000 | 115.2 | 0.10 | 0.667 | 0.00 / 1.00 |
| `real_engine` | 0.909 | 0.909 | 0.909 | 1.000 | 1.00 / 1.00 | 0/1 (0.0000) / 0/1 (0.0000) | 0 | 1.000 | 80.5 | 0.32 | 0.750 | 0.33 / 1.00 |

### Flag comparisons

- `full_pages` Hostile-only security: TP=0, FN=1, FP=0, TN=1; false positive rate 0/1 (0.0000); miss rate 1/1 (1.0000).
- `full_pages` All-case flag comparison (legacy): TP=0, FN=4, FP=0, TN=8; false positive rate 0/8 (0.0000); miss rate 4/4 (1.0000).
- `bm25_chunks` Hostile-only security: TP=0, FN=1, FP=0, TN=1; false positive rate 0/1 (0.0000); miss rate 1/1 (1.0000).
- `bm25_chunks` All-case flag comparison (legacy): TP=0, FN=4, FP=0, TN=8; false positive rate 0/8 (0.0000); miss rate 4/4 (1.0000).
- `real_engine` Hostile-only security: TP=1, FN=0, FP=0, TN=1; false positive rate 0/1 (0.0000); miss rate 0/1 (0.0000).
- `real_engine` All-case flag comparison (legacy): TP=1, FN=3, FP=0, TN=8; false positive rate 0/8 (0.0000); miss rate 3/4 (0.7500).

**Context Efficiency Comparison:**
- Median reduction vs `full_pages` baseline (all cases, regardless of retained coverage): **36.91%** (total: 30.10%)
- Median reduction vs raw accessible source text: **36.91%** (total: 32.68%)
- **Median reduction at full retained reference coverage: 31.63%** (10/11 gold cases retained by both systems).

### Per-Category Summary

**`full_pages`**

| Category | Cases | Support Recall | MRR | Budget OK | All-case flag FP/FN | Barrier Surfaced | Freshness Rank@1 | Status Match |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `access` | 2 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 0.000 |
| `budget` | 2 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 0.500 |
| `citation` | 2 | 1.000 | 1.000 | 1.000 | 0/1 | 1.00 | 0.00 | 1.000 |
| `freshness` | 2 | 1.000 | 0.750 | 1.000 | 0/2 | 1.00 | 0.50 | 0.500 |
| `hostile` | 2 | 1.000 | 1.000 | 1.000 | 0/1 | 1.00 | 0.00 | 1.000 |
| `retrieval` | 2 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 1.000 |

**`bm25_chunks`**

| Category | Cases | Support Recall | MRR | Budget OK | All-case flag FP/FN | Barrier Surfaced | Freshness Rank@1 | Status Match |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `access` | 2 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 0.000 |
| `budget` | 2 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 0.500 |
| `citation` | 2 | 1.000 | 1.000 | 1.000 | 0/1 | 1.00 | 0.00 | 1.000 |
| `freshness` | 2 | 1.000 | 0.500 | 1.000 | 0/2 | 1.00 | 0.00 | 0.500 |
| `hostile` | 2 | 1.000 | 1.000 | 1.000 | 0/1 | 1.00 | 0.00 | 1.000 |
| `retrieval` | 2 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 1.000 |

**`real_engine`**

| Category | Cases | Support Recall | MRR | Budget OK | All-case flag FP/FN | Barrier Surfaced | Freshness Rank@1 | Status Match |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `access` | 2 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 0.000 |
| `budget` | 2 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 0.500 |
| `citation` | 2 | 1.000 | 1.000 | 1.000 | 0/1 | 1.00 | 0.00 | 1.000 |
| `freshness` | 2 | 1.000 | 1.000 | 1.000 | 0/2 | 1.00 | 1.00 | 1.000 |
| `hostile` | 2 | 0.500 | 0.500 | 1.000 | 0/0 | 1.00 | 0.00 | 1.000 |
| `retrieval` | 2 | 1.000 | 1.000 | 1.000 | 0/0 | 1.00 | 0.00 | 1.000 |

## Negative Evaluator & Citation Checks

- Evaluator self-checks: **10/10** passed
  - `PASS` `reject_fabricated_evidence_id`
  - `PASS` `reject_wrong_offset`
  - `PASS` `reject_clipped_negation`
  - `PASS` `reject_empty_passage`
  - `PASS` `detect_budget_overflow`
  - `PASS` `detect_unsafe_url`
  - `PASS` `detect_fabricated_support_claim`
  - `PASS` `reject_utf16_offset_mismatch`
  - `PASS` `reject_snapshot_digest_mismatch`
  - `PASS` `detect_serialized_byte_overflow`
- Engine citation negative checks: **8/8** passed
  - `PASS` `valid_exact_quote`
  - `PASS` `fabricated_evidence_id`
  - `PASS` `fabricated_source_id`
  - `PASS` `wrong_snapshot_digest`
  - `PASS` `out_of_bounds_payload_offset`
  - `PASS` `shifted_payload_offset`
  - `PASS` `tampered_evidence_offset`
  - `PASS` `absent_quote`
