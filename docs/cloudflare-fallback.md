# Cloudflare same-model fallback: controlled rollout

Default: OFF. Groq remains primary. The only alternative is Cloudflare-hosted
`@cf/openai/gpt-oss-20b` for Groq `openai/gpt-oss-20b`. This is not an embedding
migration or a new data store. No schema changes. It does not enable guest chat,
replace web-search routing, switch the vision model or change the voice session
provider. Public Web Research synthesis can opt in independently with
`WEB_RESEARCH_CLOUDFLARE_FALLBACK_ENABLED=true` after updating its disclosure and
verifying synthetic citation acceptance. It is off by default. If enabled, it
makes one bounded alternate call on Groq HTTP 429, using only the submitted
research question and retrieved public evidence. It does not forward selected
private documents or conversation history. The existing citation and allowed-link
checks remain in force. If both providers throttle, Aqlyra returns the sourced
evidence without generated claims. Normal user-facing text and Knowledge/RAG synthesis (including
Harness grounding and repair) are eligible after explicit opt-in.

## Prerequisites

- Use a Cloudflare Workers Free account; check billing status and daily free
  quota before activation. Never upgrade billing as part of this rollout.
- Create an account-scoped Workers AI inference token. Store it only in Render
  backend secrets as `CLOUDFLARE_AI_API_TOKEN`; set `CLOUDFLARE_ACCOUNT_ID`.
- Update the service's privacy disclosure and obtain approval for sending the
  same scoped chat context / document excerpts to Cloudflare. Cloudflare's
  model documentation lists zero data retention for this model, but external
  processing still occurs. Never send raw credentials, upload storage keys or
  unrelated user records. See https://developers.cloudflare.com/workers-ai/platform/data-usage/
  and https://developers.cloudflare.com/workers-ai/models/gpt-oss-20b/.
- Deploy with `CLOUDFLARE_LLM_FALLBACK_ENABLED=false` first.
- Check provider credentials and response shape with synthetic data in isolated
  staging before setting the flag true. Do not switch production until these
  tests and all required CI checks pass.

## Behavior

Only HTTP 429 (including the existing Groq cooldown) triggers one fallback
switch within a text request. Auth, invalid responses, payload and other
errors do not trigger retries. No provider change after any streamed event.
Cloudflare text is buffered in the first release and emits the same delta and
completion contract only after a complete, usable answer. The RAG citation and
semantic verifier remain mandatory; the fallback cannot perform tools, bypass
retrieval scope, or return an unverified answer. The answer provider/model
come from the normalized generation. Agent traces also record which provider
generated each run's model calls in aggregate; rate estimates use the greater
configured primary and published fallback unit rates. Reservations remain
estimates, not guaranteed provider token caps or account quota enforcement.

## Acceptance and rollback

Check Groq normal success (no Cloudflare request); force a synthetic 429 before
output; confirm Cloudflare completes with citations; verify unknown-answer
refusal, multilingual output, owner isolation, history persistence, and
failure if both providers throttle. Compare latency and answer quality against
the unchanged Groq baseline. Test incomplete responses and streaming after
partial output. Check rate limits and Cloudflare usage dashboard. Turn the
flag off and redeploy to return to Groq-only, without data migrations.

## Legacy PR #260 reconciliation (2026-12-09)

Preserve the current main public-web fallback policy: both Cloudflare and public-web-specific opt-in flags are required by the existing registry. One alternate provider is selected after a primary 429; no third-provider retry. Current public-web citation validation deliberately does not retry a Cloudflare answer with invalid citations. The old wrapper in #260 would bypass the web-specific opt-in and add a citation-repair call; it is superseded by the current bounded registry path. Do not replace newer provider cooldown/accounting or SearXNG changes.

The opt-in synthetic startup probe retained from #260 uses only fixed fictional evidence and is OFF by default. It does not validate real private-document accuracy or production readiness. Do not enable it or change deployed environment settings in a source cleanup.
