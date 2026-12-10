# GitHub main branch ruleset - owner setup and verification

Verified source-merge state (2026-12-09): the active `aqlyra-main-production-gate`
ruleset targets the default branch, enforces all 11 job checks, deletion and
non-fast-forward protection, stale-review dismissal, resolved conversations,
and an empty bypass list. API readback reports zero required approving
reviews and `require_last_push_approval=false`. These solo-developer source
merge settings do not meet the independent production-release gate below.
The connected GitHub code integration exposes read-only Ruleset access; an
authorized owner must verify and approve any separate ruleset changes.
Do not confuse an always-on CI job with independent review.

## Owner action - tighten the existing ruleset

Open https://github.com/naim-munshi/aqlyra-rag-ai/settings/rules and edit the
existing active `aqlyra-main-production-gate` ruleset. Do **not** create a
second overlapping ruleset.

Set and save:
- Enforcement: **Active**; target the default branch (`main`) only.
- Required approving reviews: **1** (independent of the PR author; verify the saved setting).
- Require approval of the most recent reviewable push: **on**.
- Dismiss stale approvals on new commits: **on**.
- Require all review conversations to be resolved: **on**.
- Preserve all 11 required GitHub Actions job contexts listed below.
- Preserve deletion and non-fast-forward restrictions.
- Bypass permissions: **none**.

Then read the active ruleset back and verify the saved values. If GitHub
does not permit changing the existing ruleset, stop and use an authorized
repository administrator; do not work around it by weakening enforcement.

### All required check names (11)

These are GitHub **job contexts**, not merely workflow display names.
Each runs on every pull request targeting `main` in the release candidate,
to prevent permanently pending required checks on docs-only changes.

1. `Python 3.13 / PostgreSQL 16`
2. `Frontend lint, typecheck and build`
3. `Validate staging smoke contracts`
4. `Validate production Compose configuration`
5. `Build production Docker images`
6. `Native ARM64 builds + real local reverse-proxy smoke`
7. `npm security audit`
8. `Python security audit`
9. `Check Markdown links and code fences`
10. `Always-on Merge Gate`
11. `High-severity Python SAST`

GitHub must list the corresponding checks after they have run. Do **not**
select similarly named checks from untrusted external sources.

If there is no independent collaborator who can review the release PR,
add a trusted reviewer before trying to merge. Do not weaken the policy
just to obtain a green badge.

## Verify enforcement without changing production

1. Reopen the ruleset; ensure it says **Active** and targets `main`, with
   the exact 11 required job checks, one required review, latest-push approval,
   stale-review dismissal, resolved review conversations, an empty bypass list,
   and both deletion and force-push restrictions.
2. Inspect the latest release PR, including Study Abroad, and verify required checks are populated
   on its **exact current head SHA**, not on a previous commit.
3. In the intended release branch checkout, use:
   ```sh
   python3 -m unittest discover -s scripts/ops -p 'test_*.py' -v
   python3 scripts/ops/release_gate.py --expected-sha "$REVIEWED_COMMIT_SHA" --json
   ```
   Set `REVIEWED_COMMIT_SHA` to the full independently reviewed commit SHA,
   not a fresh branch lookup. By default the script checks the core release branch. If another
   branch becomes the final candidate, pass
   `--release-branch <exact-branch-name>`; never assume PR #33 is latest.
4. Expect `production_approved=false` even if the automated release gate
   passes. Real staging, incident response, backup restore and explicit
   merge/deployment approval remain separate.

A missing or inaccessible Ruleset API response must **fail closed**.
This repository's connected GitHub App cannot execute the GitHub Rulesets
admin write endpoint. The repository administrator must perform the owner
setup through GitHub Settings or another explicitly authorized admin client.

## Never do these to make checks green

- Never merge a draft release PR before owner approval and staging acceptance.
- Never disable required checks, grant broad admin bypasses, or change
  `main` directly to work around a failing check.
- Never delete or recreate production PostgreSQL volumes, uploads, or
  embeddings as part of branch protection.
- Never treat GitHub's simulated CI stack as a real, external-provider
  production acceptance environment.

See [final release acceptance](RELEASE_ACCEPTANCE.md) and
[staging validation](STAGING.md).

## Exact release-branch ruleset (14 required checks)

Use a separate active ruleset for **one exact reviewed release ref**, `refs/heads/` plus its full branch name, without exclusions or bypass actors. Keep the same independent-review, latest-push, stale-review, conversation-resolution, strict status-check, deletion and non-fast-forward controls. Require the 11 job names above and:

- `PostgreSQL 18 staged tenant RLS acceptance`
- `Frontend CSRF, XSS and proxy security regression`
- `Real semantic inference within 512MiB`

All eight required workflows run on every main/release push and PR targeting these branches, including docs-only changes. Confirm the exact checked-out candidate has these workflow definitions before configuring mandatory contexts. A connected repository writer cannot apply these administrator-only rules. Do not change or deploy the currently diverged Render branch to work around a missing check.
