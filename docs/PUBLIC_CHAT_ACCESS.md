# Public chat access — current-main consolidation

Guest chat remains default-off. When enabled, signed-out visitors may use bounded text chat; private workspace features require authentication. The existing sign-in link and legacy /guest alias remain for discoverability. No browser persistence is enabled: the current UI explicitly says chats are not saved, and tests reject localStorage. A persistent history option would require an explicit privacy/product decision, updated disclosure and acceptance tests.

## Security contract
- Vercel frontend: NEXT_PUBLIC_AQLYRA_GUEST_ENABLED, private GUEST_PROXY_SECRET. Render API: GUEST_CHAT_ENABLED, matching private GUEST_PROXY_SECRET, RATE_LIMIT_ENABLED, REDIS_URL, isolated GUEST_GROQ_API_KEY distinct from authenticated key and GUEST_GROQ_MODEL.
- Signed operation + timestamp + original IP + body digest; 30-second timestamp window; no raw IP storage. IP grouping/hashed identity and global quota remain intact (5/IP and 30 global per hour). Disabled or unavailable quota backend fails closed.
- Signed invalid bodies count toward the IP quota; only valid requests count toward the global request quota. Exact arithmetic reuses existing bounded calculator after both quotas. All other questions use the existing isolated provider; no private database, tools, web or memory.
- 20 KB body, 800-character message, four nonblank alternating history turns; no private features in request. Provider calls remain nonstreaming, 14-second configured timeout, no retry and bounded output.
- Preserve newer main API and BFF rather than legacy #246's incompatible HMAC, generic provider selection and configurable weaker quota. #289 owns separate prompt/model A/B; no unverified quality claims or hard-coded product identity added.
- Main merge is source acceptance only, not Render release activation. Real provider and signed-out acceptance require separately approved rollout; no credentials or flags changed here.

## Legacy PR #246 disposition
#300 integrated history/body validation. This follow-up preserves malformed-request quota, deterministic calculation, rejected-signature/system-role and quota-failure tests, and production example configuration. Current main already implements opt-in root chat, account gates, privacy disclosure, bounded provider, and private workspace isolation. Keep #246 open until this follow-up has passed exact-head CI and remaining public-fact/identity behavior and UI decisions are reviewed. Do not merge the old API wholesale.
