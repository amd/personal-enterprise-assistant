# Public web search

Public web search uses AMD LLM Gateway and its configured
`gpt-4.1` model. There is no enable switch, settings page, or model picker. If the
Gateway cannot complete a hosted search, the app reports the failure without
silently switching models.

Ask in the normal task chat. The agent automatically uses `search_public_web`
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

Search reuses the onboarding key through `SecretStore` and
`models.provider.resolve_key("amdoai", ...)`. `LEMONADE_AMDOAI_API_KEY` takes
precedence over stored `cloud.amd-gateway.key`. There is no second search account,
Lemonade browsing integration, or AnythingLLM dependency. The normal chat model
chooses the tool; the hosted search itself goes directly to the Gateway.

For an application key requiring attribution, explicitly set `AMD_LLM_USER_NTID`
to the calling user's AMD NTID in the backend environment. It becomes the `user`
header on every search request. The app never guesses it from the Windows login.
Personal keys may work without it; authentication failures are shown explicitly.
Credentials remain on the backend and are not included in search evidence or logs.

```http
POST https://llm-api.amd.com/openai/responses?api-version=2025-04-01-preview
Content-Type: application/json
Ocp-Apim-Subscription-Key: <resolved on backend>
```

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

The Gateway is the chosen trust boundary. The original Purview capture, local
term guard, approval queue, term lists and audit view are excluded from this
delivery. Technical success is not an independent evaluation of Gateway retention
or security-policy controls. Meeting transcripts remain separate in #194.
