# ProofSearch · A search engine for agents

ProofSearch gives an agent a short, checkable passage from a relevant page. Through [MCP](MCP.md), the agent calls `search`, reads nearby text with `evidence_slice` and checks a quotation with `citation`. It can request the full saved snapshot with `evidence` when needed. The live research path uses Produck to discover and execute search and extraction services.

Subscription terms are our worked example. The same retrieval and citation tools also work on other documents. The small neural model suggests which subscription clause to inspect next. Docker packages the app for local judging.

**Which costs less for a four-month project, $15 or $25 a month?** A year-long commitment turns the first offer into a $180 schedule. Four flexible months cost $100. ProofSearch finds the wording behind the difference, flags missing terms and lets you verify every quoted passage.

[Interactive preview on GitHub Pages](https://night-eclipse.github.io/Produck-Hackathon/) · [98-second demo video](https://night-eclipse.github.io/Produck-Hackathon/watch.html) · [Video file](review/ProofSearch-Agent.webm) · [Submission write-up](SUBMISSION.md) · [Judging checklist](CHECKLIST.md)

The [Pages preview](docs/) uses a synthetic contract and six recorded Produck traces. Try changing “may” to “will” and verify the quote. The **full app** below runs the Python model, accepts your own terms and supports fresh Produck MCP searches using your key.

## Run with Docker

Install Docker with Compose v2 or newer. The first build downloads Python, OpenSSL, CA certificates and Node.js. No local Python, database setup or API key is needed.

```sh
git clone https://github.com/Night-Eclipse/Produck-Hackathon.git
cd Produck-Hackathon
docker compose up --build -d --wait
```

Open **[http://127.0.0.1:8765/](http://127.0.0.1:8765/)**. From an extracted ZIP, open the directory containing `compose.yaml` and run just the last command.

| Task | Command |
|---|---|
| Run the offline judging suite in the running container | `docker compose exec -T proofsearch python judge.py` |
| Reproduce just the 70-case agent benchmark | `docker compose exec -T proofsearch python agent_eval.py --final` |
| Inspect startup and health | `docker compose ps` and `docker compose logs --tail 30 proofsearch` |
| Stop the app and preserve the attempt ledger | `docker compose down` |

[Health](http://127.0.0.1:8765/health) returns HTTP 200. The normal response `{"live_available":false}` means there is no server-wide key. A personal key still works through **Connect Produck**. If startup reports a port conflict, stop the other local instance. Keep the loopback address and port 8765 for the browser's origin checks.

<details><summary>Docker without Compose, or Python without Docker</summary>

Run from the directory containing the Dockerfile. The test command runs with external networking disabled. The last command starts the app in the foreground. Stop it with Ctrl+C.

```sh
docker build -t proofsearch:judge .
docker run --rm --network none proofsearch:judge python judge.py
docker run --rm -p 127.0.0.1:8765:8765 -v proofsearch-allowance:/var/lib/proofsearch proofsearch:judge
```

With Python 3.10+ installed, the app and bundled neural model use only the standard library. Run `python3 server.py` and open the same address. This native app listens only on loopback.

</details>

## Test the agent interface

Run this after starting Compose. It launches a real MCP subprocess with a synthetic battery question and requires no key.

```sh
docker compose exec -T proofsearch python -m unittest discover -s tests -p test_mcp_stdio.py -v
```

The test client initializes the session, lists the tools, searches, reads a snapshot and a small window, then verifies the quote. It also checks failure reporting during an outage. [Connect your agent](MCP.md) or [inspect the end-to-end test](tests/test_mcp_stdio.py).

Search responses are capped at 10,000 serialized bytes. Pages are treated as untrusted input. The engine flags some instruction-like passages, reports access limitations and uses available dates in ranking. These checks can miss misleading content. Exact quotation confirms wording, while semantic support remains unassessed.

## What to test in two minutes

1. **Hidden commitment** opens automatically. Compare $180 against $100. The remaining $120 after month four is scheduled spending. The actual exit charge needs review.
2. Open **Teach this session**, select **Cancellation**, then **Teach agent**. The focus changes from recurring price to cancellation. The calculation stays the same. Repeat the review to see the correction persist in this session.
3. Select **Inspect wording** and check the suggested quotation. Edit a word and recheck to see the mismatch. **Forget all feedback** resets the session.
4. Try **Competing prices** and **Missing terms**. Inspect the unanswered questions. Choose **Paste terms** for your own text. Download a memo or evidence bundle. Recheck the included example with `docker compose exec -T proofsearch python check_bundle.py review/commitment.json`.

![ProofSearch reviewing subscription terms with feedback controls](benchmarks/results/agent/coaching.png)

## Run a real Produck MCP workflow

1. Get a personal key from [Produck](https://agentic.tryproduck.com/quickstart). In the **local app**, open **Connect Produck**. Enter it in the masked field, choose one live search and press **Test connection**. This checks three routes using MCP `search` and executes no provider operation.
2. **Connect** repeats the checks and opens a session for up to 15 minutes. **Run live demo** sends a public GitHub Copilot question. Allow outbound HTTPS to [Produck MCP](https://agentic.tryproduck.com/mcp). The recording used the optional configured-key checkbox to keep the credential off screen.
3. Inspect the trace. A complete two-service run has the four steps below. Compare it with the [six saved runs](benchmarks/results/agent/live.json). Save the trace or bundle, reopen the connection panel and **Disconnect**.

| MCP call | What happens | What the next step uses |
|---|---|---|
| `search` | Discover an eligible Tavily or Exa route | Allowed search route |
| `execute` | Find candidate pages for the requested host | Selected URL |
| `search` | Discover the Firecrawl extraction route | Allowed extraction route |
| `execute` | Read the selected document | Normalized snapshot, quoted spans and open questions |

If a route fails, inspect the failure in the trace. An eligible search failure can use the remaining attempt for fallback. If extraction fails or the budget runs out, review the missing evidence. Never assume missing wording means free cancellation. See [provider code](providers.py), [session handling](connections.py) and [fault rehearsals](benchmarks/results/showcase/faults.json). The [stdio MCP server for agents](MCP.md) is a separate interface.

## Internal benchmark

**Retrieval.** On the original reserved fixtures the engine found a reference in the first five results on 10 of 11 scored questions. Median character savings on cases retaining the required evidence were 31.63% there and 88.54% on the long-form fixtures. These suites have been seen during development. [Retrieval results and limitations](benchmarks/results/continuation/verification/audit.json)

**Subscription routing.** **55/70 cases (78.57%)** matched both topic and next action on the frozen synthetic set with no session feedback. Each of seven topics had five questions with relevant wording and five without. Abstentions count as misses. This is an internal engineering measurement. The organizers assign the competition score.

| Check | Result | Evidence |
|---|---:|---|
| Correct topic / correct next action | 59/70 · 56/70 | [Frozen predictions](benchmarks/results/agent/final.json) |
| Exact suggested quotations / inappropriate inspections on missing clauses | 29/29 · 0/35 | [Evaluation method](TRAINING.md) |
| Earlier visible policy cases / required excerpts | 119/123 · 324/325 | [Regression results](benchmarks/results/agent/coach.json) |
| Stress outcomes / rejected altered quotations | 240/240 · 510/510 | [Stress report](benchmarks/results/studio/stress-revised.json) |
| Pricing combinations including cases that should withhold an estimate | 1,600/1,600 | [Template matrix](benchmarks/results/studio/matrix.json) |
| Automated tests plus HTTP, HTTPS and JavaScript checks | 203 tests passed | [Offline verification](benchmarks/results/continuation/verification/verification.json) |
| Earlier live runs across GitHub, Slack and Adobe | 6/6 extracted · 20/20 exact findings · 13/23 topics cited | [Live receipt](benchmarks/results/agent/live.json) |

The six recorded searches used 12 provider attempts and took a median 9.80 seconds. Live coverage was incomplete. A matching quotation verifies wording in a saved snapshot. It cannot prove the source is current or that a policy applies to a particular subscriber. Template checks and earlier regression cases measure narrower tasks than the frozen benchmark.

## Provider attempt allowance

Each search allows up to two provider execution attempts by default. The shared limit is 100 attempts per UTC day. Dollar costs are unknown and cancellation cannot reverse a call already sent. Set `PROOFSEARCH_DAILY_CALL_LIMIT=0` to block executions or `PROOFSEARCH_REQUEST_CALL_LIMIT=1` to allow only one attempt before starting Compose. The named volume stores the SQLite ledger under `/var/lib/proofsearch`. Native Python defaults to `~/.local/state/proofsearch/provider-calls.sqlite3`. An absolute `PROOFSEARCH_BUDGET_DB` selects another native path.

Only use a trusted local machine. The key goes to the local server and Produck. The browser retains an opaque connection handle in tab memory. Disconnect or expiry revokes it. Compose does not pass a host API key to the app. Native operators who set `PRODUCK_API_KEY` share its allowance with other local clients. Keep credentials out of source, queries, feedback and documents. Never expose the local server publicly. [Deployment boundaries](DEPLOYMENT.md)

## Model and reproducibility

A local neural network trained on 294 synthetic questions predicts one of seven concerns. A controller can suggest inspecting wording, requesting a missing clause, comparing conflicting terms, clarifying the question or reviewing a failed search. Session feedback changes the next suggestion. Permanent weight updates require explicit offline training. [Training](TRAINING.md) · [Agent prompt](AGENT_PROMPT.md) · [Design and research](FOUNDATIONS.md)

```sh
python3 judge.py
python3 verify.py --out-dir ../proofsearch-checks
```

The native checks need OpenSSL and loopback sockets. Install Node for JavaScript syntax checks. The first command prints a summary, including the stress and matrix checks. The second saves detailed release logs and [retrieval benchmarks](benchmarks/results/continuation/verification/benchmark/report.md). Neither sends provider requests.

For optional browser checks, install Python Playwright and its Chromium build on the host. With Docker running, use `python3 judge_browser.py` to exercise both the static preview and the full app. The earlier `browser_smoke.py`, `studio_browser.py` and `agent_browser.py` scripts regenerate screenshots and receipts, so run them in a disposable copy. Runtime MCP execution was recorded separately. Saved Produck development workflow replay remains unverified.
