# Quackathon review checklist

Use the three criteria from page 6 of the kickoff deck. The measurements below are internal checks. No official score or weighting is implied.

| Criterion | Try it | Evidence |
|---|---|---|
| Working product | Change the duration, verify the cancellation clause, edit one word and verify again. In Docker, teach the agent to prioritize cancellation and export a bundle. | [Web demo](https://night-eclipse.github.io/Produck-Hackathon/) · [Full walkthrough](README.md#what-to-test-in-two-minutes) |
| Multi-service workflows | In the local app, connect a personal key and follow Produck MCP route discovery and execution from search results to primary text. | [Judge instructions](README.md#run-a-real-produck-mcp-workflow) · [Six historical runs](benchmarks/results/agent/live.json) |
| Reliability | Try missing terms and conflicting prices, inspect the provider limit and run the offline checks. Test session isolation and failure handling without a paid request. | [Verification](benchmarks/results/continuation/verification/verification.json) · [Provider failure tests](benchmarks/results/showcase/faults.json) |

## Reproduction

- Start with `docker compose up --build -d --wait` at the repository root and open [the workspace](http://127.0.0.1:8765/).
- Run `docker compose exec -T proofsearch python judge.py`. Expect 203 automated tests, a 55/70 joint score, 29 exact inspections, 240 stress outcomes and 1,600 pricing combinations. The checks use no provider credits.
- See the [training instructions](TRAINING.md), [agent prompt](AGENT_PROMPT.md), [frozen results](benchmarks/results/agent/final.json) and [earlier failure cases](benchmarks/results/agent/first.json).
- Earlier Chromium receipts cover [29 core checks](benchmarks/results/continuation/browser.json), [21 connection and layout checks](benchmarks/results/studio/browser.json) and [10 learning checks](benchmarks/results/agent/browser.json). Run [judge_browser.py](judge_browser.py) with Playwright on the host for the preview and container checks.
- The live receipt records 12 provider attempts, 9.80 seconds median latency, 20/20 exact findings and 13/23 topics cited. The recording used another two-attempt workflow. Monetary cost is unknown. Saved development workflow replay remains unverified.
- Stop the app with `docker compose down`.

## Submission materials

The kickoff deck asks for a public GitHub repository, a short write-up and a video under three minutes. The organizer's form announcement also requests a live URL and team and contact details.

| Form field | Material |
|---|---|
| Public repository | [Night-Eclipse/Produck-Hackathon](https://github.com/Night-Eclipse/Produck-Hackathon) |
| What we built and how we used Produck | [Short write-up](SUBMISSION.md#short-write-up) |
| Demo video link or upload, up to 1 GB | [Video page](https://night-eclipse.github.io/Produck-Hackathon/watch.html) or [98-second WebM, 9.47 MB](review/ProofSearch-Agent.webm) |
| Live demo URL | [Interactive Pages preview](https://night-eclipse.github.io/Produck-Hackathon/) with saved evidence. Fresh Produck calls require the local app. |
| Team and contact information | Enter the team name, leader name and email, teammates and Discord handle privately in the [submission form](https://agentic.tryproduck.com/hackathon/quack/submit). |

### Publishing the preview

After pushing to a public repository, use **Settings → Pages → Deploy from a branch → main → /docs → Save**. Follow [GitHub’s publishing instructions](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site). Verify the actual site address from Pages and test all links while signed out. The preview serves only the files in [docs](docs/). It accepts no keys and makes no live API calls. Keep the Docker API on loopback.
