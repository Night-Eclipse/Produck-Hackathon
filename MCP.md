# ProofSearch MCP stdio server

[Judge guide](README.md) · [Live walkthrough](review/ProofSearch-Agent.webm) · [Latest live receipts](benchmarks/results/agent/live.json)

The browser has its own connection panel. Its temporary credentials are scoped to HTTP requests using the tab handle. The stdio host continues to use operator configuration. Never pass credentials as tool arguments.

Run `python3 /absolute/path/to/proofsearch/mcp_stdio.py` as an MCP client subprocess. It uses newline-delimited JSON-RPC on stdin and stdout; stdout is reserved for protocol messages. Python 3.10 or newer is required, with no third-party packages.

Example client configuration (replace the path with your installation path):

```json
{
  "mcpServers": {
    "proofsearch": {
      "command": "python3",
      "args": ["/absolute/path/to/proofsearch/mcp_stdio.py"]
    }
  }
}
```

The server exposes `search`, `evidence_slice`, `evidence`, and `citation`. Search defaults to the `battery` fixture and accepts the API's query, fixture scenario, domain filters, date, and bounded search options. Evidence and citation use IDs returned by searches in the same MCP process. `evidence` returns the normalized snapshot; `citation` checks integrity and exact quotation, not whether a claim is supported. Treat source material as untrusted data.

The wrapper starts a private loopback HTTP server on an ephemeral port and uses a per-process token to restrict requests to the adapter. It keeps its session cookie in memory. Its lifetime and evidence cache are tied to the subprocess. It accepts no arbitrary URL-fetch request. Search responses are capped by the local API at five results, 3,000 passage characters and 10,000 serialized bytes; snapshots may be up to 100,000 characters. Requests have bounded input and search timeout limits.

Live search is disabled unless the operator explicitly starts the subprocess with `--allow-live` and the caller also requests `mode: "live"`. Live requests can consume provider credits and use the existing provider configuration. Supply credentials securely to the process through the existing environment configuration; do not put them in tool arguments, queries, this file, or logs. A timeout does not imply that a provider call was cancelled or free.

Run the stdio integration tests from this directory with `python3 -m unittest discover -s tests -p 'test_mcp_stdio.py'`.


The complete serialized JSON-RPC response line for a successful search tool call is also capped at 10,000 bytes, including the wrapper and newline. The adapter preserves Unicode directly and applies disclosed omission if wrapping pushes a result over the cap. String request IDs are limited to 256 characters. Full snapshot downloads remain outside the compact-search cap.

The operator's persistent provider-attempt allowance applies to MCP live calls too. See [README.md](README.md#provider-attempt-allowance). The stdio adapter processes requests sequentially; HTTP/UI cancellation is available as described in the README, while a stdio caller can rely on the search deadline. Asynchronous MCP cancellation notifications are not implemented.

## Reading a small window

Send `initialize` with protocolVersion, capabilities and clientInfo (name and version), wait for the response and send `notifications/initialized`. Use the same subprocess for each step. When search returns status `failed`, the tool reports `isError: true` and preserves its explanation. Inspect limitations on a partial search even if the tool succeeded.

After search, pass the evidence ID to `evidence_slice`. This example uses the first fixture record from the included battery bundle. Run a battery search in the same session first.

```json
{"name":"evidence_slice","arguments":{"evidence_id":"ev_e0ebf9021e23543367a572cc60ba6e23","length":160}}
```

The default start is the passage start. An explicit start is absolute in the normalized snapshot. Length defaults to 800 with a range of 1–2,000 code points. Continue with `next_start` until null. A slice may include context beyond the quoted passage. Only the returned passage is eligible for `citation`. Limit expansion at the client to control context usage.

## Decision research

Call `search` with the following arguments for an offline case.

```json
{"workflow":"research","mode":"fixture","scenario":"commitment","query":"Can I cancel Acme Pro after four months?"}
```

For a credit-consuming call, enable live mode as above and use one exact public host. Omit the publication date filter because the extracted page has no verified publication date.

```json
{"workflow":"research","mode":"live","include_domains":["docs.github.com"],"query":"GitHub refund policy subscriptions cancellation billing refunds","max_results":2,"timeout_ms":30000}
```

Read `review.state`, `review.findings` and `trace`. Follow each finding’s evidence ID, start, end and quote to `citation`. An exact quote establishes wording. Check plan, date and applicability manually. See [research limits](TRAINING.md).

## Showcase updates

The same `search` tool and HTTP `POST /v1/search` accept this document review. It works with live access disabled.

```json
{"mode":"local","workflow":"research","query":"What is the monthly price, minimum term and cancellation policy?","documents":["Studio Pro costs $18 per month with a 12-month commitment.","Cancellation requires 30 days of written notice."]}
```

Send one or two nonempty public texts of up to 12,000 characters each and 24,000 encoded JSON bytes together, within the 32,768-byte HTTP body cap. Leave out scenario and web filters. Allow at least one page and result per input. The server gives supplied text inert proofsearch://document identifiers. Reuse the process or session to verify citations. The serving process receives and temporarily retains text. No provider is called.

In live research only, `search_provider` selects `tavily` (default) or `exa`. Exa first skips Tavily entirely and can use Firecrawl on the second attempt. Changing the browser selector sends no request. Pressing Search in live mode may consume credits.


## Next action guidance

For research searches, read the optional top-level `next_step` object. The topic comes from a local MLP. Actions are `inspect`, `request`, `compare`, `clarify` or `retry`. Use the evidence ID and half-open Unicode offsets on an inspection to verify the span with `citation`. A request contains a suggested question. Ask before spending more credits. Compaction can omit optional advice to retain evidence. The interactive coaching endpoint belongs to the browser session. The stdio host has no training tool. See the [operating prompt](AGENT_PROMPT.md).
