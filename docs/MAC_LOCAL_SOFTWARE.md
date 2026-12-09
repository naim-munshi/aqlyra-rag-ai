# Aqlyra full software on macOS — local private startup

Use this when Docker Desktop is running on your Mac and you want the
**actual** Next.js + FastAPI + PostgreSQL/pgvector + Redis application,
not the publicly hosted scripted portfolio preview.

This deployment is **local to your computer only** and is not safe to
publish through Tailscale Funnel, Cloudflare Tunnel, port-forwarding,
or an Internet-facing reverse proxy.

## Use the merged `main` release

PR #36 has been merged into `main`; Study Abroad is retained. Use the
current default branch for new Mac acceptance runs. The historical
`release/core-without-study-abroad-20261027` branch is still the source
for the existing Render services, but it is not the current full-stack
development baseline.

In the existing checkout, first inspect local changes. If `git status --short`
shows edits you need, stop and preserve them before switching branches.

```bash
cd ~/aqlyra-rag-ai
git status --short
git fetch origin
git switch main
git pull --ff-only origin main
git rev-parse HEAD
bash scripts/ops/mac_local_up.sh
```

The latest verified main release at the time of this update is
`ae75660987c82763fcb1dbf57d98ab50d69009e2`. Re-check `git rev-parse HEAD`
after pulling rather than pinning future local runs to this SHA. Running
this local stack does not merge or deploy anything.

If the repository does not exist yet:

```bash
cd ~
git clone https://github.com/naim-munshi/aqlyra-rag-ai.git
cd aqlyra-rag-ai
bash scripts/ops/mac_local_up.sh
```

**Requirements:** Docker Desktop Engine running, Docker Compose v2,
Python 3, Git, and free disk for Python/Node images. The script uses
the existing backend and frontend Dockerfiles; Node.js does not need
to be installed on the host.

The script:
1. Creates `backend/.env` only when missing, without overwriting existing
   secrets; replaces exactly the repository's known placeholder
   `SECRET_KEY` with a private random key; sets mode 600.
2. Rejects a production-marked environment and verifies the full
   Docker configuration binds its local services to loopback only.
3. Builds and starts **PostgreSQL/pgvector, Redis, FastAPI, Next.js**
   and the **Mailpit** local SMTP inbox, using the existing persistent
   PostgreSQL and document volumes.
4. Waits for Docker health checks and tests the backend readiness,
   login HTML, and local inbox.

No database or upload volume is wiped, and no paid cloud resource is
created. Existing non-placeholder configuration and credentials stay
unchanged.

## Local acceptance checklist

Use synthetic data only. The local launcher starts a real app/database stack,
but it does not create a public HTTPS deployment and does not replace the
GitHub Actions security/E2E checks.

1. Register test account A, retrieve its six-digit code from Mailpit, verify,
   and sign in.
2. Upload a small synthetic Markdown or PDF file in A's workspace and wait
   until processing completes. Confirm A can see the document and its content.
3. Sign out. Register a separate test account B using a different synthetic
   email address, verify through Mailpit, and sign in. Confirm B sees no
   documents, conversations or Study Abroad cases belonging to A.
4. Sign back in as A and verify the Study Abroad workspace remains available.
   Use only synthetic case details; do not enter passport data or real
   application records.
5. Check backend readiness and the frontend login page again after a restart.

The exact-head GitHub Actions **Native ARM64 Full-stack Predeploy** workflow
also runs automated two-account HTTP checks against disposable PostgreSQL /
pgvector and Redis. PR #247's exact-head CI passed 13/13, including native ARM64 full-stack
acceptance. That is an automated Linux ARM64/container acceptance run, not a
manual test on this physical Mac. This local checklist remains to be completed
on the Mac before claiming Mac-specific acceptance. The workflow uses deterministic CI providers and does not prove
live HTTPS, real SMTP/Google OAuth, real-model quality, voice-provider behavior,
or offsite backup recovery.

To inspect the running local stack without deleting volumes:

```bash
docker compose --env-file backend/.env -f docker-compose.yml \\
  -f docker-compose.mac-local.yml --profile production ps
```

To stop containers while retaining the database and uploads, use:

```bash
docker compose --env-file backend/.env -f docker-compose.yml \\
  -f docker-compose.mac-local.yml --profile production stop
```

Do not use `down -v` or prune volumes. No Cloudflare/Quick Tunnel is enabled
by this procedure; keep the app loopback-only until a separate public HTTPS
staging design and its authentication controls are reviewed.

## Recover a diverged Mac checkout without rewriting Git history

When `git pull --ff-only origin main` fails because the local branch has
diverged, **do not** run `git reset --hard`, force-pull, or delete the
existing checkout. You can run the reviewed current `main` in a separate
detached worktree without rewriting the original repository:

```bash
cd ~/aqlyra-rag-ai
git status --short --branch
git fetch origin main
git worktree list

# Only create a fresh worktree when the destination does not yet exist.
if [ ! -e "$HOME/aqlyra-rag-ai-live" ]; then
  git worktree add --detach "$HOME/aqlyra-rag-ai-live" origin/main
fi

cd ~/aqlyra-rag-ai-live
git log -1 --format='%h %s'
test -f scripts/ops/mac_local_up.sh
```

Verify that the displayed commit matches the reviewed GitHub main
before starting. If `~/aqlyra-rag-ai-live` already exists, do not
blindly reuse it; inspect `git status`, `git rev-parse HEAD`, and
`git worktree list` instead. The worktree shares Git objects but does
not overwrite the original worktree's files, branch or uncommitted edits.

**Important: Docker Compose project identity and existing data.**
By default Compose derives its project name from the checkout directory:
`aqlyra-rag-ai` and `aqlyra-rag-ai-live` can use *different*
`postgres_data` and `uploads_data` volumes. That isolation keeps the
original data untouched but means the new worktree might appear to have
an empty database. The app's fixed container names can also conflict
with running containers from the original checkout. Before startup,
inspect without stopping or removing anything:

```bash
docker ps -a --filter 'name=aqlyra-' --format '{{.Names}} {{.Status}}'
docker volume ls --format '{{.Name}}' | grep 'aqlyra' || true
```

If old Aqlyra containers (including stopped ones) exist, stop here and resolve the
container-name collision deliberately; do not delete or prune containers
or volumes. For a new, isolated local instance, after checking that no
old services are in the way, run `bash scripts/ops/mac_local_up.sh`
from the new worktree. Its `backend/.env` is also separate from the
original checkout's `backend/.env`.

Do **not** set `COMPOSE_PROJECT_NAME` to the original project's name
merely to make data appear in the new worktree. Doing so may attach
the new application code to an existing database and automatically run
Alembic migrations against it. Reuse an existing project/volume only
after identifying its owner, making a verified backup and reviewing
migration compatibility. Never run `docker compose down -v`,
`docker volume prune` or destructive Git cleanup as a recovery shortcut.

## Open the real software

- **Login:** <http://127.0.0.1:3000/login>
- **Register:** <http://127.0.0.1:3000/register>
- **Verification inbox:** <http://127.0.0.1:8025>
- **Backend readiness:** <http://127.0.0.1:8000/api/v1/readiness>

Register using a test email address. The backend creates an actual
verification challenge and delivers its email to **Mailpit**, which
intercepts test mail on your Mac. Read the six-digit code in
`http://127.0.0.1:8025`, enter it on Aqlyra's verification page,
and verify you can log in and reach the actual authenticated workspace.
No verification email is delivered to a real external mailbox in this
environment.

Mailpit's SMTP server has **fake/insecure authentication** on the
private Docker network specifically for local testing. Port 1025
is **not** published to the host; only the test inbox UI is exposed
on `127.0.0.1:8025`. The local Compose overlay deliberately keeps
FastAPI, frontend, Postgres and Mailpit bound to loopback. The app's
production configuration always requires SMTP TLS.

## AI capabilities are separate from infrastructure readiness

Initial `backend/.env` config selects deterministic test embeddings
and a deterministic LLM. Real database/auth/document endpoints are
running, **but deterministic outputs do not demonstrate genuine model
inference or semantic retrieval**.

Before claiming real RAG/AI capabilities, configure genuine LLM and
embedding providers in your private environment. Keep compatible
384-dimensional embedding configuration, use dedicated test
documents and verify citation grounding and refusal behavior.
Never share credentials in chat, screenshots, or GitHub.

Google login additionally needs matching Google Client IDs.
Realtime voice requires an active LiveKit configuration and voice
worker. These integrations are not enabled by this local script.

## Troubleshooting without losing data

From the repository root:

```bash
docker compose \
  --env-file backend/.env \
  -f docker-compose.yml \
  -f docker-compose.mac-local.yml \
  --profile production ps

docker compose \
  --env-file backend/.env \
  -f docker-compose.yml \
  -f docker-compose.mac-local.yml \
  --profile production logs --no-color --tail 80 backend frontend mailpit
```

If localhost port 3000, 8000, 5432, or 8025 is already taken by a
different process, do not kill or delete unrelated services blindly.
Inspect conflicts first. The startup script is safe to rerun.

Never run `docker compose down -v`, `docker volume prune`,
or `docker system prune --volumes` to troubleshoot; those can
destroy the database or uploads.

## Public production is separate from this local stack

The public deployment is separate: the Vercel frontend
`aqlyra-ai.vercel.app` and Render API
`aqlyra-api-free-launch.onrender.com` are independently deployed services.
This local Compose stack does **not** connect to or update those services.
Public health/readiness checks passing do not prove durable upload storage,
off-site backup recovery, real SMTP/OAuth acceptance, or provider-backed
AI quality. The live API currently reports local storage writes disabled
and artifact storage as ephemeral-test-only.

Do not expose the local test Mailpit inbox, Docker DB ports, or deterministic
fake model mode to the Internet. Do not treat running this local profile as
a production deploy. For public-host changes, use the separately reviewed
staging and deployment procedures in [STAGING.md](STAGING.md).
