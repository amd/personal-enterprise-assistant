# Public web search

Public web search requires a compatible, configured gateway with access to hosted
search. A standard installation without a gateway can still search local work.
When hosted search is unavailable, the app reports that on the reply.

Ask in the normal task chat. The agent automatically uses the `web` tool with `action="search"`
for public research, current public facts, and public examples. There is no
separate prompt, search panel, mode, or button. A small status beside the reply
says **Searched the web** or **Web search unavailable**, based on the actual tool
result. Source links appear in the answer. Search preserves the selected task
and conversation binding. Local chat continues to work when a web request fails.

Only the supplied query and fixed options go to the Gateway. Conversation history,
task evidence, mail, calendar items, and transcripts are not automatically attached.
The hosted model may generate several public search queries and summarizes the
results. Inspect cited sources before relying on the answer.

## Connection

The hosted connector uses the existing supported gateway registration and resolves
its key on the backend. Configuring a different model gateway for chat does not
add hosted search capability to it. The connector submits the query to the gateway's
Responses API using its web search tool. The request body has this form:

```json
{
  "model": "gpt-4.1",
  "input": "the supplied public query",
  "tools": [{"type": "web_search"}],
  "tool_choice": "required",
  "max_output_tokens": 4096,
  "instructions": "Answer concisely in at most 300 words, with source citations."
}
```

## Results and limits

Search-backed status requires both a completed response and a completed hosted
`web_search_call` with a search action. HTTP 200 or plausible prose alone is
insufficient. The normal chat reply cites the returned HTTP(S) `url_citation`
sources and distinguishes web evidence from local evidence. The status does not
claim success merely because the model requested the tool. It persists when the
conversation is reopened. No excerpts or publication dates are invented.

Each search makes one Gateway request, without automatic retries or failover.
HTTPX's 15-second timeout applies per network phase/inactivity, not as a guaranteed
total deadline. Requests have a 4,096 output-token budget and request a concise
answer; tool evidence is capped at 12,000 characters and five source links.
These are display limits, not a bound on the hosted service's search count.

Missing credentials, authentication, rate limits, unsupported model/tool,
timeout, network failure, malformed responses, incomplete responses, missing
completed searches, and empty answers have distinct visible outcomes. Failure is
never silently replaced by local search or presented as no matching results.

## Storage and scope

Run `cos db migrate` after upgrading source installations: migration 019 adds
`web_search_results`. Queries, sanitized answers, citations and retrieval times
are conversation evidence readable offline. Reopening a
chat makes no new search request. Deleting a chat removes its web evidence,
including protection against an in-flight search restoring it.

Reported input, cached input, and output tokens enter the existing usage ledger
as `web_search` cloud usage, including paid Responses that fail to complete a
search-backed answer. Hosted-search fees beyond reported token counts are not
represented by the token ledger. Application events contain only provider,
outcome, citation count, and thread identifier; exact queries remain in local
conversation storage. The backend also emits `web_search.started` when searching.

Web results never automatically become synced items, tasks, project rules or
calendar proposals. They remain untrusted data and cannot authorize tool actions.
Calendar writes retain their existing confirmation gate.
