# From a billing question to a checkable decision

ProofSearch helps a reviewer check a subscription offer against its cancellation terms. A user needs the price, billing unit, binding period, exception and unanswered questions. A quote verifier handles only one part of that job. The product should preserve the wording and help a person spot what is missing before acting.

## What the research changes

| Research | Product decision | Verification |
|---|---|---|
| [ContractNLI, Koreeda and Manning, 2021](https://aclanthology.org/2021.findings-emnlp.164/) studies inference with document-level evidence and exceptions. | Search outside the strongest sentence for qualifying clauses. Surface contrary amounts and missing terms. | Score required excerpts and review state separately. ContractNLI uses NDAs. Its accuracy does not transfer to this billing task. |
| [ALCE, Gao et al., 2023](https://aclanthology.org/2023.emnlp-main.398/) separates citation quality from answer quality. | Link checklist items to precise spans. Check the stored passage and finding independently. | Exact matching measures literal integrity only. ProofSearch has no trained entailment judge. |
| [Carbonell and Goldstein, 1998](https://www.cs.cmu.edu/~jgc/publication/The_Use_MMR_Diversity_Based_LTMIR_1998.pdf) balance novelty and relevance. | Rerank fine print in matching sources to reduce repeated language within a tight result budget. | Compare missing excerpts on identical inputs. This revision also changes vocabulary, so a before/after difference cannot be attributed solely to reranking. |
| [ReAct, Yao et al., 2023](https://arxiv.org/abs/2210.03629) interleaves observations and actions. | A fixed controller checks search results before allowing a second tool execution. The page supplies data only. | A rejected host, failed route or exhausted allowance prevents extraction. No model-generated code is needed. |
| [τ-bench, Yao et al., 2024](https://arxiv.org/abs/2406.12045) measures consistent completion over repeated trials. | Repeat the same requests and track both passes, including failures. | Retrieval and citation integrity are measurable live. Correct interpretation requires labeled answers. |

## Scoring and constraints

For query term t, let f be its frequency in a document of length L, n the number of documents containing t, N the total count and A the mean length. The existing engine sums this BM25 contribution over distinct query terms.

    log(1 + (N − n + 0.5)/(n + 0.5)) × 2.2f / (f + 1.2(0.25 + 0.75 L/A))

Term frequency saturates and longer documents pay a length penalty. Sentence quality, freshness and archived status then affect ranking. A high retrieval score has no probabilistic interpretation. The research path keeps the primary document ahead of snippets.

For extra conditions, take up to 64 distinct candidate spans per document. Let S contain the main passage and already selected extras. Each round selects a nonoverlapping span x with the largest utility.

    R(x) = min(1, (scope matches + 2 × has_digit)/5)
    J(x,y) = |tokens(x) ∩ tokens(y)| / max(1, |tokens(x) ∪ tokens(y)|)
    U(x) = 0.65 R(x) − 0.35 max over y in S of J(x,y)

Tokens include numbers. Exact repeats are removed. At most two extras per matching source can be selected. The weights are engineering choices. Lexical similarity can suppress opposite statements that differ by one word. A bounded result can omit relevant conditions.

A base illustration uses decimal monthly rate × months for an explicit fixed term. Scope checks withhold it for ambiguity, incomplete retrieval or conflicting terms. It excludes taxes, optional items and any actual early-exit settlement. An open checklist item means no qualifying wording was identified. Even a matched phrase needs human interpretation.

## API boundaries

1. A browser posts to `/v1/search`, or an agent invokes the local stdio `search` tool which uses the loopback API. A research request needs one public hostname in live mode. [Client examples](MCP.md).
2. The adapter posts JSON-RPC to Produck. It negotiates MCP 2025-06-18, sends the initialized notification, includes the protocol version and any issued session ID, and reads JSON or SSE. An expired session on a read-only lookup can trigger one fresh handshake. An execute call with uncertain billing is never repeated after a session 404. See the [transport specification](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports).
3. The local [route qualification](benchmarks/results/agent/live.json) and [execution receipts](TRAINING.md) document the hosted tools. Produck `search` looks up a route via `produck.getRoute`. Produck `execute` runs a fixed `produck.call` with serialized arguments. Route identity, method, path and readiness constrain execution. Product-specific route cards can expose fewer fields than direct provider docs.
4. [Tavily search](https://docs.tavily.com/documentation/api-reference/endpoint/search) uses `include_domains`, `max_results` and `content`. An eligible transient failure can use [Exa](https://exa.ai/docs/reference/search) with `includeDomains`, `numResults` and text. The second attempt then leaves no extraction allowance. Invalid auth is terminal.
5. [Firecrawl scrape](https://docs.firecrawl.dev/api-reference/endpoint/scrape) receives one filtered HTTPS URL and a Markdown format request. Off-host returned metadata, flagged partial results and empty text cannot qualify as primary evidence. Reported metadata cannot prove the provider's entire redirect path. The two-attempt cap counts provider executions, not all HTTP messages or monetary cost.
6. Normalization, retrieval and review run locally. The browser can inspect the exact character range, export and recheck normalized snapshots. The 10,000-byte search response budget is separate from the passage character budget. A saved bundle is unsigned. No automatic purchase or cancellation takes place.

## Reading the measurements

Required excerpt recall = literal reference fragments found in at least one returned passage / all required fragments. State agreement = matching review labels / cases. Calculation agreement includes expected refusals. Integrity = exact verified findings / emitted findings. A missing finding earns no positive credit in excerpt recall. These are separate denominators.

For c successes in n attempts on one task, the τ-bench consistency estimator at k is C(c,k)/C(n,k). For two runs with k = 2, only two successes count. Shared caches, source changes and a tiny sample limit statistical interpretation. Successful retrieval can coincide with an unresolved policy. Repeated calls are distinct from replaying a saved Produck workflow.
