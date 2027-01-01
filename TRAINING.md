# What ProofSearch learns

## Model and decision boundary

The classifier ranks **one primary subscription topic** from a question. A different concern can still matter. The checklist and human reviewer cover the rest. The model cannot write policy terms, choose a payment, approve a refund or execute another provider call.

The training set has 294 synthetic English questions, 42 per class. Word indicators, character trigrams and seven domain patterns yield 1,745 weighted features. Training applies inverse document-frequency weighting and L2 normalization, then a 32-unit ReLU hidden layer and seven-way softmax. Full-batch Adam minimizes cross-entropy with L2 regularization on the matrices over 80 epochs. Training uses seed 472. The packaged JSON weights use ordinary Python arithmetic at inference. Development cross-validation scored 266/294 and informed feature selection.

When key signals are absent or the top softmax score is below 0.45, the application can ask for clarification. Softmax is uncalibrated. `agent.py` separately checks returned evidence and looks for topic-specific wording. A suitable span offers an inspection link. Missing wording offers a question. Conflicts and failures take precedence. Exact text may still concern a different customer or date.

## Two ways to improve

**In-session adaptation.** In a review, expand **Teach this session**, select a topic and click **Teach agent**. The server receives just the existing review ID and chosen label. It stores a correction using a set of hashed question tokens. Exact sets take priority. Otherwise at least three shared tokens, Jaccard similarity of at least 0.72 and a lead of at least 0.15 over a different topic are required. Close matches can still be wrong. **Forget all feedback** resets this memory. Related browser tabs may share the evidence session. An authenticated gateway scopes it to the user. Browser feedback never trains the shared model automatically.

The memory is bounded to 32 recent sessions, 32 corrections per session and eight recent contexts. Sessions expire after 30 minutes without a review. Restarting the process clears memory. Token hashes are sensitive and do not guarantee anonymity. The separately issued browser credential expires after 15 minutes. Disconnecting it does not erase corrections.

**Durable retraining.** After teaching, the optional export downloads the current question and topic only, in plain text. A human should remove names, account details, secrets and duplicate questions first. The trainer accepts distinct queries of at most 500 characters and at most 1,000 total rows. Keep private examples and candidates outside the repository. No data is uploaded.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-training.txt
python train_agent.py --output ../baseline.json
python train_agent.py --feedback ../approved.jsonl --output ../candidate.json
```

These commands require unused output paths. For private evaluation, copy the project to a fresh private directory and replace only its `agent_weights.json` with the candidate. Start a fresh process. Run `python3 agent_eval.py`, `python3 agent_eval.py --audit`, `python3 coach_eval.py` and the offline checks. Collect a new independent test for promotion. A candidate changes the model digest and requires a new freeze and new measurement receipts. Never replace prior measurements in place. The frozen final audit shipped here belongs to the original model. Never publish a private candidate's vocabulary without reviewing it.

## Internal scorecard

| Set | Joint first use | Same cases after development |
|---|---:|---:|
| [First 56](benchmarks/results/agent/first.json) | 37/56 | [56/56](benchmarks/results/agent/regression56.json) |
| [Next 42](benchmarks/results/agent/audit.json) | 31/42 | [42/42](benchmarks/results/agent/regression42.json) |
| [Final 70](benchmarks/results/agent/final.json) | **55/70 (78.6%)** | No tuning on this set |

The first model used 224 examples. We added 70 training examples and refined language features after opening the 56-case set. The 42-case author supplied three paragraphs per scenario. The first loader rejected them because the UI accepts two documents. We joined the paragraphs in order with blank lines for every case before scoring, preserving text and labels. The first score motivated improvements to term duration, stopped renewals and fee exceptions. We froze the [final files](benchmarks/results/agent/final-freeze.json) before scoring the last set. No normalized question matched training or either development suite exactly. Similar language is still possible.

The final set contains ten questions per topic, five with explicit wording and five without. A joint pass requires both the correct topic and the expected action. Any suggested inspection must pass the actual snapshot and quote checks. The scorer runs the local retrieval and review pipeline, default topic model and response compaction with no user memory. It counts failures and abstentions. It does not grade semantic entailment or whether the best possible span was chosen.

| Final metric | Result |
|---|---:|
| Correct topic | 59/70 |
| Correct action | 56/70 |
| Joint passes for price, term, cancellation, refund, fees, renewal, exceptions | 8, 7, 9, 9, 9, 7, 6 out of 10 each |
| Clarifications | 10 |
| Suggested inspection when the label required asking | 0/35 |
| Inspections offered when wording was present | 29/35 |
| Suggested spans with exact verification | 29/29 |

A [separate controlled exercise](benchmarks/results/agent/coach.json) teaches seven deliberately invented phrases. All seven previously prompted clarification. All seven focused on the taught topic on repeat and after adding one word. Different sessions stayed independent, removing the supporting wording prevented inspection, and reset removed the corrections. The exercise measures limited personalization. It does not establish transfer to unfamiliar policies.

Eight older, visible policy suites matched 119/123 review states and retained 324/325 required excerpts. All 328 returned findings matched their snapshots. The [240 stress cases](benchmarks/results/studio/stress-revised.json) and [1,600 price combinations](benchmarks/results/studio/matrix.json) recheck cost arithmetic and withholding under controlled variations. Their scores are separate from the topic model.
