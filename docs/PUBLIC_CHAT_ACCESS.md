# Public chat access and account-gated features

## User experience

- A signed-out visitor opens the home route and sees the chat composer directly when the public-chat rollout flag is enabled.
- There is no visible "Guest mode" or separate guest landing page.
- Text chat is available without an account.
- Selecting the file-attachment control opens an account-required prompt. Private documents, Knowledge/RAG, saved conversations, personal memory, projects, Study Abroad and agent features continue to require an authenticated account.
- The existing authenticated workspace and its conversation persistence are unchanged.

## Anonymous conversation storage and privacy

Anonymous chat turns are stored only in the current browser profile under `aqlyra:public-chat:v1`. The browser sends only the last four turns as conversational context to the public chat API. The backend does not create a user, conversation, message, memory, document or project row for this flow.

This is browser-local storage, not an account backup. Clearing the site's browser data removes the local conversation. Uninstalling a PWA does not reliably clear the origin's browser storage on every browser/OS combination; do not promise that uninstall alone always deletes the data.

The question and bounded recent turns are sent to the configured LLM provider to produce a response. Users should not enter sensitive/private information into this public chat. The LLM provider's own data-handling terms apply.

## Required rollout configuration

Public chat stays disabled unless all server-side controls are configured.

### Vercel frontend

Set these variables for the production deployment:

- `NEXT_PUBLIC_AQLYRA_GUEST_ENABLED=true`
- `GUEST_PROXY_SECRET=<same-random-secret-as-render>`

Generate a new secret with `openssl rand -hex 32`. It must be at least 32 characters and must never use a `NEXT_PUBLIC_` prefix. The frontend proxy signs the raw bounded request body together with Vercel's `x-vercel-forwarded-for` value and a timestamp.

### Render API

Set these variables on the API service:

- `GUEST_CHAT_ENABLED=true`
- `GUEST_PROXY_SECRET=<same-random-secret-as-vercel>`
- `REDIS_URL=<configured-redis-url>`

The backend verifies the HMAC signature, validates the IP address and rejects signatures older than 120 seconds. Redis is required. The guest IP rate limit is enforced even when the global authenticated-user rate-limit switch is disabled. Default limit: `GUEST_CHAT_REQUESTS_PER_HOUR=5` (configurable, bounded 1–100).

If the feature flag, secret, signature or Redis rate limiter is missing/unavailable, the backend fails closed and public chat is unavailable. Do not disable the guest limiter to make the route work.

## Release and deployment notes

The source change must be reviewed and merged before rollout. The existing Render API service is connected to the `release/core-without-study-abroad-20261027` branch, not `main`. A merge into `main` alone does not deploy the backend guest route to that Render service. Coordinate the reviewed backend commit with the existing release branch before any production deployment. Do not rename the Render branch or change its service mapping as part of this feature.

No deployment, production database migration, or account-data mutation is required by the code change itself.
