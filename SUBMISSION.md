# ProofSearch

[Interactive demo](https://night-eclipse.github.io/Produck-Hackathon/) · [Watch the walkthrough](https://night-eclipse.github.io/Produck-Hackathon/watch.html) · [Download the video](review/ProofSearch-Agent.webm) · [Run with Docker](README.md#run-with-docker)

## Short write-up

ProofSearch is a search engine for AI agents. It returns short passages with source links and exact offsets. An agent can request nearby context and verify a quotation against the saved text. Our demo shows why this matters. A $15 monthly plan can cost $180 for a four-month project if the agent misses the annual commitment.

We use Produck MCP `search` to discover eligible services and `execute` to find relevant pages with Tavily or Exa. The selected URL feeds a second discovery and execution step with Firecrawl. ProofSearch extracts the governing wording, shows each provider attempt and flags missing or conflicting terms. Reviewers can correct the agent’s focus, check exact quotations against saved snapshots and export evidence for offline verification.

Six recorded live searches across GitHub, Slack and Adobe produced 20 verifiable findings and covered 13 of 23 requested topics. On 70 frozen synthetic questions, the agent chose the right topic and next action 55 times. We report unanswered questions so reviewers can see where evidence ends.

## How to try it

The web demo runs an interactive synthetic example and shows recorded operations. For fresh MCP calls, run the full app locally, choose **Connect Produck**, test a personal key, authorize one search and choose **Run live demo**. [Judging checklist](CHECKLIST.md) · [Live receipt](benchmarks/results/agent/live.json) · [Benchmark method](TRAINING.md)
