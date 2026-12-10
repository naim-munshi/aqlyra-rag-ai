# Aqlyra Voice — LiveKit Cloud Build ($0) deployment

**Status (2026-11-12 snapshot): prepared and CI-testable, NOT live-deployed.** The old Railway trial expired and the Railway voice worker has no active deployment. This guide preserves Aqlyra's existing FastAPI / Next.js / Neon / Groq / LiveKit architecture. It is an operator reference only: do not run `create` or `deploy` until the owner separately authorizes the operation and an isolated, synthetic-data staging target is ready. Never connect this worker to the production Neon database or copy production application/provider secrets into it. The provider quotas below are a dated snapshot; re-check the official plan before any operation.

## Why this hosting option?

LiveKit Cloud Build is $0/month and does not require a credit card. Unlike a 512 MB web-host free instance, it supports purpose-built LiveKit agent deployment. Its **hard monthly ceilings** include **1,000 hosted agent-session minutes**, **5 concurrent hosted agent sessions**, and **$2.50 of LiveKit Inference usage**. Quotas are shared across free projects, and an exhausted allowance causes requests to fail, not unlimited free use. Groq free-tier rate limits also apply. This is appropriate for a free, limited demo, **not unlimited production service**.

The free Build plan can cold-start a hosted worker in **10–20 seconds**, so the frontend now allows **45 seconds** for the agent to join before showing a clear unavailable error. Check actual readiness before calling a voice deployment complete.

Sources (always re-check before deployment):
- [LiveKit pricing](https://livekit.com/pricing)
- [LiveKit free quotas, concurrency, and cold starts](https://docs.livekit.io/deploy/admin/quotas-and-limits/)
- [LiveKit agent deployment guide](https://docs.livekit.io/deploy/agents/quickstart/)
- [LiveKit Cloud secrets](https://docs.livekit.io/deploy/agents/secrets/)

## Account-owner action required

Any LiveKit Cloud project must be selected and authenticated by its owner. No LiveKit Cloud account/CLI login has been authorized in this assistant session, so no live agent has been created. For a future canary, use a dedicated project or deployment identity isolated from production and synthetic accounts/documents only. Do not point the worker at the existing production Neon database, production Redis, or real-user storage. **Never paste tokens, API secrets, SSH keys, or database URLs into ChatGPT or a GitHub issue.** Only the account owner should select a project and set up secrets.

1. Sign in to [LiveKit Cloud](https://cloud.livekit.io/) and verify the project uses **Build / $0**.
2. Install the official [LiveKit CLI](https://docs.livekit.io/reference/developer-tools/livekit-cli/). On macOS with Homebrew, run `brew install livekit-cli`; then verify that the binary is on PATH with `command -v lk` and `lk --help`. The earlier `zsh: command not found: lk` error means the CLI is not installed or is not on PATH.
3. Run `lk cloud auth`; this opens a browser so the owner can authorize the LiveKit Cloud project.
4. Run `lk project list` and select a **staging-only** project. Do not reuse the project referenced by production `LIVEKIT_URL` for this canary. If the provider plan cannot isolate a staging project/agent from production identities and data, stop; do not substitute production credentials.

## Prepare private runtime settings (never commit)

Create a **private** file outside the repository, for example `~/.config/aqlyra/voice.env`, populated only with staging-specific credentials: a staging `SECRET_KEY`, isolated staging `DATABASE_URL`, staging Redis, and a dedicated low-quota staging model key. Use synthetic test accounts and documents only. `APP_ENV=production` may be retained to exercise production security defaults, but the database/storage/provider endpoints must all be isolated staging resources. Never copy the production database URL or production secrets.

```dotenv
APP_ENV=production
DATABASE_URL=<existing Neon Postgres connection string with SSL>
SECRET_KEY=<existing Aqlyra app secret>
GROQ_API_KEY=<existing Groq API key>
LLM_PROVIDER=groq
VOICE_AGENT_NAME=aqlyra-voice
VOICE_STT_MODEL=whisper-large-v3
VOICE_TTS_MODEL=cartesia/sonic-3.5
VOICE_TTS_DEFAULT_LANGUAGE=en
# Add REDIS_URL and the current RAG, embeddings, memory, and isolation settings
# required by the existing backend (keep identical to the verified environment).
```

**Important:** This snippet is a template, not usable credentials. The worker reads conversations and Knowledge data from the database URL supplied to it, so it must point to the isolated staging database containing only synthetic test data. Verify the cloud egress path, database SSL requirements, and service access; use a dedicated least-privilege database role and staging storage. The LiveKit Cloud secret store injects `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` automatically: **do not set them in voice.env**.

```bash
chmod 600 ~/.config/aqlyra/voice.env
export AQLYRA_VOICE_SECRETS_FILE="$HOME/.config/aqlyra/voice.env"
```

## Deploy using existing Dockerfile.voice

The repository already contains a separate backend API Dockerfile and voice-worker Dockerfile. The deployment script packages a temporary, minimal build context using **only** `backend/Dockerfile.voice`, `backend/app`, and voice requirements, then runs the official `lk agent` CLI. This avoids any backend service rebuild or duplicate source tree.

From the repository root:

```bash
# First-time registration (pick a suitable region when prompted)
bash scripts/ops/deploy-livekit-cloud-free-voice.sh create

# For later code changes, reuse the saved agent ID/config:
bash scripts/ops/deploy-livekit-cloud-free-voice.sh deploy

# Check worker state:
bash scripts/ops/deploy-livekit-cloud-free-voice.sh status

# Debug logs (CLI uses your authenticated default project)
lk agent logs
```

The agent ID and LiveKit project reference are saved **locally** in `~/.config/aqlyra/livekit-voice.toml` (not in GitHub). The script does not ingest or upload `voice.env` as Docker build context; the LiveKit CLI sends it to the provider's encrypted runtime secrets store. The provider may label the sole free deployment as a production agent; that label does not authorize access to Aqlyra production data. Deploy only an isolated canary with synthetic staging data and only after explicit owner approval. If the free plan cannot provide the required environment/data isolation, do not deploy.

## Staging acceptance checklist (not a production go-live authorization)

1. `lk agent status` shows a deployed canary whose dispatch name is `aqlyra-voice`, and its LiveKit project matches the **staging** FastAPI environment.
2. An authenticated voice session joins a room. **Do not mistake an established WebRTC room for a connected AI agent.**
3. Validate speech transcription, reply, and TTS playback with a real browser microphone in Bangla, Japanese, English, and code-switching.
4. Verify speaking over the assistant interrupts correctly; document what is supported and what is still limited.
5. Test document-grounded voice using synthetic staging documents and two staging accounts; verify conversation persistence only in the isolated staging database.
6. Test cold-start behavior and a second synthetic staging account; check LiveKit metrics, session limits, and staging-provider rate-limit errors.
7. Monitor the Free Build inference/session quota in the LiveKit dashboard. After the monthly cap is exhausted, surface a clear unavailable notice; do not auto-upgrade.

## Why not Render, Koyeb, or Oracle right now?

The old Railway worker peaked around **0.98 GB RAM** in the seven-day operational sample. Render/Koyeb web-service free tiers provide 512 MB and sleep when inactive; that is not a stable match. OCI Ampere A1 **Always Free** is an excellent longer-running alternative (up to 2 OCPUs / 12 GB RAM within current Always Free limits), but requires account verification, available capacity, SSH and server administration. The existing [Oracle deployment guide](ORACLE_ALWAYS_FREE.md) is retained; neither OCI nor Railway changes are made here.

**Security note:** Do not disable protected GitHub branch rules, open database network access publicly without controls, place credentials in git, or upgrade a free account without owner approval. The script is idempotent for subsequent `deploy` runs when its local state file exists, but the first `create` must be run by an authenticated owner.
