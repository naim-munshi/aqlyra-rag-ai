# Aqlyra full software on macOS — local private startup

Use this when Docker Desktop is running on your Mac and you want the
**actual** Next.js + FastAPI + PostgreSQL/pgvector + Redis application,
not the publicly hosted scripted portfolio preview.

This deployment is **local to your computer only** and is not safe to
publish through Tailscale Funnel, Cloudflare Tunnel, port-forwarding,
or an Internet-facing reverse proxy.

## Use the reviewed PR #36 release branch

**Do not pull `main` for this staging setup.** The release candidate is on
`release/core-without-study-abroad-20261027`; its historical branch name
does not mean Study Abroad is excluded. Study Abroad is included in PR #36.

In the existing checkout, first inspect local changes. If `git status --short`
shows edits you need, stop and preserve them before switching branches.

```bash
cd ~/aqlyra-rag-ai
git status --short
git fetch origin
if git show-ref --verify --quiet refs/heads/release/core-without-study-abroad-20261027; then
  git switch release/core-without-study-abroad-20261027
else
  git switch --track -c release/core-without-study-abroad-20261027 origin/release/core-without-study-abroad-20261027
fi
git pull --ff-only origin release/core-without-study-abroad-20261027
bash scripts/ops/mac_local_up.sh
```

The reviewed candidate at the time of this guide is
`665e1fbf32fb1c5afb8138f39b2af5caf6b40bb2`. Verify the checked-out
commit with `git rev-parse HEAD` before testing. This is an unmerged PR
branch; running it locally does not merge or deploy anything.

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
pgvector and Redis. The immediately preceding code head
`665e1fbf32fb1c5afb8138f39b2af5caf6b40bb2` passed all 14 checks; the
current documentation-only update must complete its own exact-head CI before
it is considered green. The workflow uses deterministic CI providers and does not prove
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

## Public hosting is a different release gate

Your `aqlyrax.vercel.app` frontend is **not connected** to this local
FastAPI instance. It remains the labelled demo until there is
a hardened, authenticated HTTPS backend with a reachable database,
persistent private uploads, rate limits, real SMTP and provider
credentials. Do not expose the local test Mailpit inbox, Docker DB
ports, or deterministic fake model mode to the Internet.

The next release step after successfully testing local registration,
login, upload and retrieval is a separate production-grade Mac hosting
profile or a verified Always Free cloud VM. Consult
[STAGING.md](STAGING.md) for full acceptance criteria.
