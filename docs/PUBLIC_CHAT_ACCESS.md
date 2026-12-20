# Public chat access — current-main consolidation

Guest chat remains default-off. When enabled, signed-out visitors may use bounded text chat; private workspace features require authentication. The existing sign-in link and legacy /guest alias remain for discoverability. No browser persistence is enabled: the current UI explicitly says chats are not saved, and tests reject localStorage. A persistent history option would require an explicit privacy/product decision, updated disclosure and acceptance tests.

## Security contract
- Vercel frontend: NEXT_PUBLIC_AQLYRA_GUEST_ENABLED, private GUEST_PROXY_SECRET. Render API: GUEST_CHAT_ENABLED, matching private GUEST_PROXY_SECRET, RATE_LIMIT_ENABLED, REDIS_URL, isolated GUEST_GROQ_API_KEY distinct from authenticated key and GUEST_GROQ_MODEL.
- Signed operation + timestamp + original IP + body digest; 30-second timestamp window; no raw IP storage. IP grouping/hashed identity and global quota remain intact (5/IP and 30 global per hour). Disabled or unavailable quota backend fails closed.
- Signed invalid bodies count toward the IP quota; only valid requests count toward the global request quota. Exact arithmetic reuses existing bounded calculator after both quotas. All other questions use the existing isolated provider; no private database, tools, web or memory.
- 20 KB body, 800-character message, four nonblank alternating history turns; no private features in request. Provider calls remain nonstreaming, 14-second configured timeout, no retry and bounded output.
- Preserve newer main API and BFF rather than legacy #246's incompatible HMAC, generic provider selection and configurable weaker quota. The shared response policy uses the verified product identity. Live quality requires separate evaluation.
- Main merge is source acceptance only, not Render release activation. Real provider and signed-out acceptance require separately approved rollout; no credentials or flags changed here.

## Legacy PR #246 disposition
#300 integrated history/body validation. This follow-up preserves malformed-request quota, deterministic calculation, rejected-signature/system-role and quota-failure tests, and production example configuration. Current main already implements opt-in root chat, account gates, privacy disclosure, bounded provider, and private workspace isolation. #300/#301 passed and merged. #246 is reconciled on current main without replacing the secure guest API. The narrow public-office guard, explicit founder questions and bounded founder followups are retained using existing verified product facts. No live web calls or administrative configuration details; no claimed document access or private residential address. Ordinary self-description and language-quality improvements remain in #289 for the independent real-model A/B. Keep current no-save UI and sign-in links rather than reintroducing browser persistence or removing discoverability. Original proposal retained as a parent; no production settings changed. Require exact-head CI before merge.

## Converse model selection

For normal text on Groq, both entry points use the same response instructions,
LLM_MODEL and LLM_REASONING_EFFORT. LLM_QUALITY_ROUTING_ENABLED controls the
same allowlisted complex-request selection for both. The guest API uses only
GUEST_GROQ_API_KEY. GUEST_GROQ_MODEL remains required for rollout and is the
isolated fallback configuration when signed-in chat uses another provider.
Cross-provider parity is not supported. There is no retry on an account key.

Guest output follows the selected token budget up to 2,048 tokens, with a
4,000-character response limit. Reject incomplete or oversized answers without
silently cutting them off. Check the dedicated key's model permissions, token
quota, completion rate and 14-second timeout before rollout. The hourly request
quotas are unchanged. No new persistence or access to authenticated context.

For acceptance, compare fresh sessions with the same text and web off, no saved
memory, files or tools. Include Bengali, Banglish, Japanese and English, short
requests and complex comparisons. Score correctness, instruction following,
language, completeness and latency independently of exact wording. The existing
400-token prompt A/B is a separate historical comparison, not proof of parity.
