# CLAUDE.md — POS Backend

Read this file fully before doing anything in this repository.

## What this is

POS (Personal Operating System) is a mobile-first daily planning app (iOS first, Android later).
This repo is the FastAPI backend. The mobile app lives in the separate `pos-mobile` repo.
The founder (Razz) is the product owner and final approver of every change.

Authoritative documents, in order of precedence:

1. POS 02 Master PRD v1.0 (product baseline)
2. POS 04 Core Technical Architecture v1.0 (architecture baseline)
3. Approved feature PRDs (for example, Voice v1 PRD `POS-VOICE-PRD-001` v1.0)
4. Approved milestone specifications given to you in the prompt
5. Docs in `docs/` and the merged code + tests (evidence of what exists)

A recommendation, draft, mockup or diagram is NOT an approval. If a requirement is unclear or
conflicts with these documents, stop and ask. Do not resolve product questions yourself.

## How we work (mandatory)

Every piece of work is one milestone with an ID (for example `VOICE-M3`). The steps are:

1. **Spec**: the founder gives you an approved milestone prompt. Implement only that scope.
2. **Implement**: smallest change that satisfies the spec. No refactors, renames, formatting
   sweeps or "while I'm here" fixes outside scope. If you find a real problem outside scope,
   report it; do not fix it.
3. **Validate**: run every command in "Validation" below and fix failures you caused.
4. **Report**: finish with the Implementation & Validation Report (template at the end).
5. **Founder review**: the founder reviews the report and diff (often with a separate reviewer).
6. **Git**: the founder runs all Git commands. You provide copy-paste commands only.

## Git rules

- Never run `git commit`, `git push`, `git merge`, `git rebase`, `git reset --hard`,
  `git stash drop`, `git checkout -- <file>`, branch deletion, or any force operation.
- Read-only Git is fine: `git status`, `git diff`, `git log`, `git show`, `git branch`.
- Branches are created from `develop`: `feat/<name>`, `fix/<name>`, `chore/<name>`.
  Flow: feature branch → `develop` → `staging` → `main`, by pull request, founder-approved.
- At the end, give the founder the exact commands in one code block:
  create/switch branch (if not already), `git add` of the specific files, commit message
  (conventional style, e.g. `feat(voice): add voice entry capability flag`), push.

## Never

- Never deploy, change hosted infrastructure, or touch staging/production data.
- Never add, upgrade or remove a dependency in `requirements.txt` unless the milestone
  explicitly approves that exact package and version.
- Never commit or print secrets. Never read or print `.env` values in output.
- Never log personal content (titles, notes, emails, tokens, speech). Logs carry codes and IDs only.
- Never change a released API contract in a breaking way. Additive, versioned changes only.
- Never edit an applied Alembic migration. New schema changes get a new revision.

## Stack

- Python 3.12 (CI uses 3.12), FastAPI, Pydantic 2, SQLAlchemy 2 (sync) + Psycopg 3, Alembic,
  Redis (rate limiting), Argon2id, PyJWT, AES-GCM, Resend (email), pytest + HTTPX.
- Modular monolith. Layers and dependency direction (see `docs/backend-architecture.md`):
  `API → application → domain`; infrastructure implements application ports;
  only composition (`app/main.py`) wires configuration, framework and infrastructure.
  Domain imports nothing from FastAPI, SQLAlchemy or infrastructure.
- API conventions (`docs/api-conventions.md`): prefix `/api/v1`, safe error envelope
  `{code, message, request_id, details[]}`, `X-Request-ID`, explicit OpenAPI operation IDs,
  closed schemas, cursor pagination (default 50, max 100).
- Persistence rules: `docs/relational-standards.md`, `docs/migrations.md`.
- Background work: outbox + jobs + finite worker tick (`docs/background-jobs.md`,
  `docs/devops/staging-worker-tick.md`).

## Key existing contracts (do not break)

- `POST /api/v1/plan/items` — shared Today/Plan creation. Required `Idempotency-Key`.
  Body: `title` (1–200), `scheduled_for_date`, `timezone` (IANA), optional
  `scheduled_start_at`/`scheduled_end_at` (explicit offset; end requires start),
  `is_priority`. Same key + same body → original 201; same key + changed body →
  409 `plan_item_idempotency_conflict`.
- `GET /api/v1/today` — includes `capabilities.actions` (used by mobile to show actions).
- `GET /api/v1/plan`, notification inbox endpoints, `PUT /api/v1/account/timezone`.
- Notification producers: plan starting-soon 15 min before start; Today remaining at 18:00
  account timezone; 90-day inbox retention.
- The mobile app consumes `openapi.json`. Any API change must update the OpenAPI output and be
  listed in the report so the frontend can regenerate its types.

## Validation (run all; report results)

```bash
source .venv/bin/activate
python --version                      # must be 3.12.x
python -m pytest
python -m compileall app
python -c "from app.main import app; print(app.title, app.version)"
```

Postgres-dependent tests skip without `POS_TEST_DATABASE_URL`. If the milestone touches
persistence, state clearly whether live PostgreSQL tests ran or were skipped.

## Known issues (do not fix unless the milestone says so)

- `README.md` and `CONTRIBUTING.md` still describe a "local mock service with an in-memory
  store"; the service now uses PostgreSQL, Alembic and Redis.
- Legacy mock routes `/{resource}`, `/{resource}/{item_id}` and `/demo/reset` are still mounted.
- `CONTRIBUTING.md` says `feature/*`; actual practice is `feat/*`.
- GitHub Actions staging scheduler workflow is not in the repo yet (only `ci.yml`).

## Current work: Voice v1 (POS-VOICE-PRD-001)

Voice is an on-device input method on mobile; speech never reaches the backend.
Backend scope for Voice is milestone **VOICE-M3** only:

- Add `voice_entry.create` to Today `capabilities.actions` when allowed by
  `VOICE_ENTRY_MODE` (`off` | `allowlist` | `on`, default `off`) plus an account allowlist.
- Accept optional `X-POS-Entry-Source` (`manual` | `quick_log` | `voice`) on plan-item
  creation; unknown values ignored; not part of the idempotency hash; recorded only as a
  content-free log event (source, status, latency bucket).
- No new table, no migration, no new create endpoint.

Do not start VOICE-M3 until the founder gives you the approved milestone prompt.

## Implementation & Validation Report (end every milestone with this)

```
# <Milestone ID> — Implementation & Validation Report
Repo / branch / base commit:
Scope implemented: (bullets, mapped to spec requirement IDs)
Out of scope / not done: (and why)
Files changed: (path — one-line purpose)
API contract changes: (endpoints, schemas, OpenAPI diff summary, or "none")
Migrations: (revision id, or "none")
Config / env changes: (new variables with defaults, or "none")
Security & privacy review: (what was checked)
Validation results: (each command + pass/fail + counts; skipped tests and why)
Manual verification steps for the founder: (numbered, each with expected result)
Risks / follow-ups:
Frontend handoff notes: (what mobile needs to know)
Git commands: (single copy-paste block)
```
