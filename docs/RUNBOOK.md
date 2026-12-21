# Guru — Runbook

Operational procedures for running, exercising, and debugging Guru.

> **Scope.** This runbook covers **local development and the evaluation/experiment suite**.
> Guru still has no production deployment — auth is stubbed until Phase 10 and hardening is
> Phase 11 (see [ROADMAP.md](ROADMAP.md)) — but the release, readiness, backup and recovery
> path now exists and lives in **[OPERATIONS.md](OPERATIONS.md)**. Read that one for deploying,
> what to alert on, rolling back, and restoring a backup.

**Related:** [OPERATIONS.md](OPERATIONS.md) (deploy, monitor, recover) ·
[README.md](../README.md) (setup + commands) ·
[MASTERPLAN.md](MASTERPLAN.md) (why) · [TECHNICAL_DESIGN.md](TECHNICAL_DESIGN.md) (how) ·
[ROADMAP.md](ROADMAP.md) (what's landed).

---

## 1. Start and stop the stack

Guru needs four things running for full functionality: **infrastructure** (Postgres/Redis/RustFS),
the **API**, a **worker**, and optionally the **frontend**.

```bash
# Infrastructure — Postgres (5433), Redis (6379), RustFS (9000/9001)
docker compose up -d
docker compose ps                      # all services should be "running"/healthy

# API (terminal 1)
uv run poe dev                         # http://localhost:8000

# Worker (terminal 2) — REQUIRED for ingestion and memory write-back
uv run poe worker

# Frontend (terminal 3)
cd frontend && npm run dev             # http://localhost:5173
```

**Verify each layer:**

```bash
curl -s localhost:8000/health                      # API  → {"status":"ok"}
docker compose exec postgres pg_isready -U guru    # DB   → accepting connections
docker compose exec redis redis-cli ping           # Redis→ PONG
curl -s localhost:9000/health -o /dev/null -w '%{http_code}\n'   # RustFS → 200
curl -s localhost:11434/api/tags | head -c 200     # Ollama → JSON list of pulled models
```

**Stop:**

```bash
docker compose down          # stop services, keep data volumes
docker compose down -v       # stop AND DELETE all data (Postgres, Redis, RustFS)
```

---

## 2. Who am I acting as?

There **is** a login, and Clerk owns it — see [§11 Identity](#11-identity-s21) for the whole
picture. For everyday local work the short version is:

- With no `GURU_CLERK_SECRET_KEY` set, the app builds and runs with no sign-in panel at all.
  `POST /api/v1/auth/dev-login` issues a session for the `dev` learner with **no credential**,
  and the sign-in page shows a "Development sign-in" button in dev builds. This is the mode
  `poe dev`, the test suite and the browser journeys all run in.
- `GURU_DEV_AUTO_LOGIN=true` is what keeps that endpoint alive. Production refuses to *start*
  while it is on ([app/core/release.py](../app/core/release.py)).
- Anything you poke at manually accumulates rows under the `dev` learner. See
  [§8 Cleanup](#8-data-hygiene--cleanup) before wondering why that learner has 20 conversations.

Posting an address to dev-login (`{"email": "you@example.com"}`) signs you in as that account
instead, creating it if needed — which is how the Playwright journeys get a fresh account per
run now that there is no registration form to drive.

---

## 3. Database operations

```bash
uv run poe db-upgrade                 # apply all migrations (alembic upgrade head)
uv run poe db-downgrade               # roll back exactly one migration

# Create a new migration after changing app/models/
uv run alembic revision --autogenerate -m "short description"
# ALWAYS read the generated file before committing — autogenerate misses
# server defaults, enum changes, and index/constraint renames.

uv run alembic current                # which revision is applied
uv run alembic history --verbose      # full migration history
uv run poe db-check                   # fail if a model has drifted from the migrations
```

`db-check` is `alembic check`: it autogenerates against the live database and fails if that
would produce any operation — i.e. someone changed `app/models/` without writing the migration.
CI runs it, so a drifted model is caught before it reaches anyone else's database.

`db-upgrade` also creates and upgrades LangGraph's checkpoint tables
(`python -m app.agent.checkpointing migrate`, under an advisory lock). Processes no longer run
that DDL: a process whose checkpoint schema is missing or behind serves chat on volatile paused
state and logs `checkpointer.schema_behind` (and `/ready` shows `durable_checkpoints: false`).
**A LangGraph upgrade may need `poe db-upgrade` before it is deployed.**
A process that cannot *reach* the database at startup (paused, restarting) also serves on
volatile state, but keeps retrying — every 5 s, doubling to 60 s (`checkpointer.retry_failed`)
— and goes durable by itself when it answers (`checkpointer.recovered`); no restart needed.

**Open a psql shell:**

```bash
docker compose exec postgres psql -U guru -d guru
```

**Nuke and rebuild the database** (destroys all local data):

```bash
docker compose down -v && docker compose up -d
sleep 5 && uv run poe db-upgrade
```

> Migration `0001` enables the `vector` and `pg_trgm` extensions. If you point Guru at a fresh
> Postgres that is **not** the pgvector image, `db-upgrade` fails at extension creation.

---

## 4. Models and providers

Code never names a model. It asks for a **role**; the registry resolves the role to
`provider:model` from settings ([app/core/config.py](../app/core/config.py)).

| Role | Used for | Dev default |
| ---- | -------- | ----------- |
| `FAST` | High-volume cheap work (KC tagging, classification) | `ollama:llama3.2` |
| `SMART` | Default tutoring, grading, notes | `ollama:llama3.2` |
| `GENIUS` | Hardest reasoning | `ollama:llama3.2` |
| `VISION` | OCR of scanned pages / video frames, and marking photos of hands-on tasks (W8) — **must be multimodal** | `ollama:llama3.2-vision` |
| `EMBED` | Embeddings — dimension must match `GURU_EMBED_DIM` | `ollama:nomic-embed-text` |

**Run fully local (default):**

```bash
ollama serve                                    # if not already running as a service
ollama pull llama3.2 && ollama pull llama3.2-vision && ollama pull nomic-embed-text
```

**Point a role at a cloud model** — edit `.env`:

```bash
GURU_MODEL_SMART=openrouter:anthropic/claude-sonnet-4-6
GURU_MODEL_GENIUS=openrouter:anthropic/claude-opus-4-8
GURU_OPENROUTER_API_KEY=sk-or-...
# or: GURU_MODEL_SMART=anthropic:claude-sonnet-4-6 + GURU_ANTHROPIC_API_KEY=sk-ant-...
```

Restart `poe dev` (and `poe worker`) after changing `.env` — settings are cached per process.

> **Two traps.** (1) `VISION` **must** resolve to a multimodal model or scanned-PDF/video ingestion
> fails at the OCR step. (2) Changing `EMBED` to a model with a different output dimension is a
> **schema migration** — the pgvector column is fixed-width. Update `GURU_EMBED_DIM`, write a
> migration, and re-embed existing chunks; otherwise inserts fail on dimension mismatch.

---

## 5. Ingesting content

Ingestion is asynchronous: the endpoint returns `202 Accepted` immediately and a **worker** does the
real work. **If `poe worker` is not running, sources sit unprocessed forever.**

```bash
# Upload a file (subject_id/topic_id optional — they scope KC auto-tagging)
curl -X POST localhost:8000/api/v1/sources/upload \
  -F "file=@/path/to/lecture.pdf" \
  -F "subject_id=<uuid>"

# Watch it progress
curl -s localhost:8000/api/v1/sources | jq '.[] | {id, origin, status, error}'
curl -s localhost:8000/api/v1/sources/<source_id>/chunks | jq 'length'

# Query the index
curl -X POST localhost:8000/api/v1/retrieve \
  -H 'content-type: application/json' \
  -d '{"query":"what is gradient descent","limit":5}'
```

**Format prerequisites**

| Input | Needs |
| ----- | ----- |
| PDF / DOCX / PPTX / XLSX / EPUB / text | nothing extra |
| Scanned PDF (image pages) | a multimodal `VISION` model |
| Audio | `uv sync --extra asr` (faster-whisper) |
| Video | the `asr` extra **and** `ffmpeg`/`ffprobe` on `PATH` |
| Web link | disabled in v0; upload a local file instead |

`POST /sources/link` remains as a deprecated compatibility endpoint returning 403. URL retries also
return 403. Legacy queued URL jobs fail terminally without fetching or extracting content, retaining
their existing blobs and chunks. Stored sources and citations remain readable; the tutor only
searches stored material. Markdown images cannot automatically request external content.

Tuning knobs (`ocr_concurrency`, `embed_batch_size`, `embed_concurrency`, `kc_tag_concurrency`,
`kc_tag_min_confidence`, `max_upload_bytes`) all live in `app/core/config.py` with inline rationale.
DB writes stay serialized regardless of concurrency settings — only network/CPU work parallelizes.

### Stages, slots and resuming (S37)

An ingestion job runs in stages that each commit, recorded in `sources.stage`:
extract (text saved to `ingest/{source_id}/extract.json.gz` in the object store) → embed
(chunks in `staged_chunks`, committed per window of `GURU_EMBED_BATCH_SIZE ×
GURU_EMBED_CONCURRENCY`) → publish (one transaction: old chunks superseded, cited ones kept;
staged rows become live; the source is `done`) → tag (concept tags). A retry or a reclaimed
lease resumes at the recorded stage, so OCR, transcripts and embeddings are never paid twice;
nothing reads `staged_chunks`, so retrieval never sees half a source. The tag stage holds a
lease like any job, so the sweep never starts a second one on a large source. A refused tag stage
leaves the source `done` and searchable with `stage = 'tag'`; the reconcile sweep retries it
up to `GURU_INGEST_MAX_ATTEMPTS`, then logs `ingest.tagging_abandoned`. A job takes an exact
global slot (`GURU_INGEST_MAX_CONCURRENT_JOBS`, 4) and one of its learner's
(`GURU_INGEST_MAX_JOBS_PER_LEARNER`, 2) as advisory locks, or leaves the source `pending`; a
finishing job dispatches the waiting upload whose learner runs fewest jobs (none for a learner
at their cap), so two busy learners cannot keep every slot between them. Deleting a source or an account removes its
saved extraction and staged rows.

---

## 6. The evaluation & experiment suite

Four distinct tools. Only the first is free and automatic.

### 6.1 Deterministic eval — free, offline

```bash
uv run poe eval        # grading + tracer suites; no model, no DB. Exits non-zero on any failure.
```

### 6.2 Config sweeps + MLflow (Phase 9a) — ⚠️ calls real models

Define a matrix; every cell runs the harness suites and logs one MLflow run.

```yaml
# tests/eval/experiments/my-sweep.yaml
name: my-sweep
suites: [rubric]                 # which harness suites to run
axes:
  smart:                         # candidate models for the SMART role
    - {provider: openrouter, model: claude-sonnet-4-6}
    - {provider: ollama,     model: llama3.2}
gen_config: [{}]                 # see below — only declared settings are accepted
toggles: {}
```

**A sweep may only vary what it can actually apply.** `gen_config` keys and `toggles` names are
checked against `tests/eval/sweep/settings.py` when the config loads, and an unknown one is
refused before the first paid call. Varying a setting nothing applies would produce two identical
runs reported as a comparison — a wrong answer, not a missing one. Currently declared:

| setting | kind | suite | effect |
| --- | --- | --- | --- |
| `kc_tag_min_confidence` | `gen_config` | `kc_tagging` | confidence a predicted tag must reach to be kept (0.0–1.0) |
| `strict_kc_tagging` | `toggle` | `kc_tagging` | shorthand for `kc_tag_min_confidence: 0.7` |

Nothing tunes the `rubric` or `retrieval` suites yet; adding a knob means declaring it there and
wiring it through `run_cell`. Each run also records every role's resolved `provider:model` (not
only the swept ones), the settings **as applied**, and a digest of the golden case file it scored
against, so a run can be reproduced from its own record.

```bash
uv run poe sweep tests/eval/experiments/my-sweep.yaml
uv run poe sweep-report --experiment my-sweep              # leaderboard (quality desc, cost tie-break)
uv run poe sweep-report --experiment my-sweep --compare <RUN_A> <RUN_B>   # pairwise ablation diff

# Browse runs in the MLflow UI
uv run mlflow ui --backend-store-uri file:./mlruns         # http://localhost:5000
```

A failed cell logs `status=failed` and **never aborts the sweep** — always check the leaderboard for
failed rows before trusting a comparison. Results land in `mlruns/`; per-case report artifacts are
staged in `sweep-artifacts/<name>/`. Both are gitignored.

### 6.3 Real-data datasets (Phase 9b) — needs a live DB, no model

```bash
uv run poe build-calibration-dataset
# → writes tests/eval/datasets/tracer-calibration.json (GITIGNORED — never commit learner data)
```

Mines the `LearningEvent` log into per-`(learner, KC)` sequences and scores the tracer with
prequential (predict-then-update) replay through the *production* estimator. Prints
`0 sequences` if you have not run any sessions yet — that is expected on a fresh DB, not a failure.

### 6.4 DSPy prompt optimization (Phase 9c) — ⚠️ calls real models

```bash
uv run poe compile-prompt kc_tagging    # BootstrapFewShot → app/prompts/artifacts/kc_tagging.json
uv run poe prompt-report kc_tagging     # baseline vs compiled on the held-out dev split
```

`prompt-report` prints `baseline(uncompiled)=… compiled=… delta=±…` and logs two MLflow runs.

**Commit the artifact only if the delta is a win:**

```bash
git add app/prompts/artifacts/kc_tagging.json
git commit -m "chore(9c): commit compiled kc_tagging artifact"
uv run poe check     # confirm the committed artifact loads cleanly
```

If the delta is negative or zero, leave the artifact uncommitted — the runtime keeps using the
uncompiled fallback, which is the safe default.

### 6.5 Retrieval recall + plan (S76) — needs a live DB, no model

```bash
uv run poe retrieval-recall                # 40k synthetic chunks (a few minutes)
uv run poe retrieval-recall --rows 5000    # quicker, less representative
```

Seeds its own throwaway database (`<db>_recall`) and reports three things about the vector arm:
which plan Postgres actually chooses for the scoped query, that plan's recall against the same
query forced onto an exact scan, and what the HNSW index would give instead across
`hnsw.ef_search`. It exists because whether retrieval is exact or approximate is the planner's
decision, not ours, and the two fail in completely different ways.

As of 2026-09-08 the answer is **exact**: the join to `sources` keeps the planner on
`ix_chunks_source_id`, so the HNSW index is never reached and costs about 4 µs per chunk the
learner owns. Recall figures for the index-reachable shape are a *lower bound* — the vectors are
synthetic and near-uniform, which is close to worst case for a graph index. See S76 in the
suggestions tracker for the numbers and what they do and do not license.

### 6.6 Stranded ingestion jobs (S36/S37)

A source row is committed before its ingestion job is enqueued — they cannot be one
transaction, because Redis is not in the database. So a queue outage between the two leaves a
source nobody will ever process, and a worker that dies mid-job leaves one marked PROCESSING
that nobody is working on.

The worker sweeps for both every `ingest_reconcile_interval_seconds` (default 120). To force a
sweep — after the worker has been down long enough to build a backlog, or to see what one
would collect:

```bash
uv run poe reconcile-ingestion     # prints requeued=N abandoned=N
```

Re-enqueueing is always safe: the *claim* decides who actually runs the job, so a duplicate
delivery finds nothing to take. What the sweep cannot fix is a source that has burned through
`ingest_max_attempts` — those are parked as FAILED with their last real error, and a learner
retries one deliberately:

```bash
curl -X POST localhost:8000/api/v1/sources/<id>/retry     # 409 while a job holds the claim
```

If sources are being abandoned in numbers, the useful question is *which* error they carry:
a terminal one (unsupported type, robots-blocked, over the per-job budget) is working as
intended, while a transient one repeated three times means the provider or store is unwell.

---

## 7. Before you merge

```bash
uv run poe check     # lint + type-check + full test suite — the gate. Must be green.
```

The suite runs **fully offline** (FakeProvider for LLMs, fakes for ASR/demux, in-memory broker), so
a green local run means a green CI run.

**Live-model tests are opt-in.** The provider integration test, the eval rubric suite and vision
OCR call a real local model; they skip unless `GURU_LIVE_MODEL_TESTS=1` and Ollama has a matching
model pulled:

```bash
GURU_LIVE_MODEL_TESTS=1 uv run poe test
```

They used to run automatically whenever Ollama happened to be reachable, which is why `poe test`
could take twenty minutes on a laptop and twenty-five seconds in CI, and could fail on a model's
mood rather than on the code. Pre-commit hooks (`uv run poe hooks-install`) catch
format/lint/type issues before they reach a commit.

**Tests run on their own database.** `poe test` first runs `poe test-db-init`, which creates and
migrates `<your database>_test` (derived from `GURU_DATABASE_URL` — same host, same credentials)
and points the suite at it. This is not cosmetic: several tests assert on *global* rows (total
`llm_calls`, event counts) and claim the fixed `dev` learner handle, so a dev server writing to the
same database makes them fail for reasons that have nothing to do with the code. If you see a burst
of unrelated failures, check you aren't overriding `GURU_DATABASE_URL` to a database something else
is using.

CI runs ten gates: format and lint; type-check; this suite; migrations (applied, checked for
drift, round-tripped); a real Redis queue test; the API contract against the frontend's generated
types; frontend lint, tests and build (`build` is `tsc -b`, so it is the frontend's type-check
too); and the Playwright browser journeys. One aggregate job, `CI`, is green only when all are.

**`main` requires the `CI` check (S58).** A PR cannot merge until `CI` is green; administrators
can still push directly (docs go straight to `main`). The browser journeys recreate their `_e2e`
database at every backend start, so a local run begins empty like CI — unless Playwright reuses a
backend you left running (`reuseExistingServer` outside CI); run with `CI=1` to be sure. The
journeys run with administrator visits switched on (`GURU_IMPERSONATION_ENABLED=true` in
`scripts/e2e-backend.sh`).

> **Check the frontend with `npm run build`, never `npx tsc --noEmit`.** The root `tsconfig.json`
> is solution-style (`"files": []` plus project references), so a bare `tsc --noEmit` type-checks
> *zero* files and exits 0 on code it never read. Only `tsc -b` follows the references.

After changing any response schema, regenerate the frontend's API types, or the client compiles
against a contract the server no longer serves:

```bash
uv run poe api-types
```

`openapi-typescript` is fetched per-run rather than installed: it declares a peer dependency on
TypeScript 5, the frontend is on 6, and `npm ci` refuses the conflict. It generates correct output
against 6 — the constraint is stale, not real — but keeping it out of the dependency graph means
`npm ci` stays strict instead of being run with `--legacy-peer-deps`, which would hide the next
conflict too. The version is pinned at the call site.

---

## 8. Data hygiene & cleanup

**Everything you do manually accumulates under the `dev` learner.** To clear it out:

```sql
-- in: docker compose exec postgres psql -U guru -d guru
DELETE FROM learners WHERE handle = 'dev';
```

> ⚠️ **`llm_calls` rows are NOT deleted with the learner.** That FK is `ON DELETE SET NULL`
> (deliberately — cost history outlives the account), so deleting a learner leaves orphaned
> `llm_calls` rows with `learner_id = NULL`. Clear them explicitly if you want a truly clean slate:
> `DELETE FROM llm_calls WHERE learner_id IS NULL;`

**Gitignored artifacts** (safe to delete anytime, regenerated on demand):

| Path | What |
| ---- | ---- |
| `mlruns/` | MLflow local tracking store |
| `sweep-artifacts/` | Per-case sweep report artifacts |
| `tests/eval/datasets/*.json` | Mined real-data eval sets — **never commit** |
| `.venv/`, `.pytest_cache/`, `.ruff_cache/`, `.ty_cache/` | Tool caches |

---

## 9. Troubleshooting

| Symptom | Likely cause | Fix |
| ------- | ------------ | --- |
| `connection refused` on startup | Postgres on **5433**, not 5432 | Check `GURU_DATABASE_URL`; `docker compose ps` |
| `db-upgrade` fails creating extensions | Not the pgvector image | Use the compose Postgres (`pgvector/pgvector:pg17`) |
| Uploaded source never leaves pending | **No worker running** | Start `uv run poe worker` |
| Upload returns 413 | Exceeds `max_upload_bytes` (1 GiB default) | Raise `GURU_MAX_UPLOAD_BYTES` or split the file |
| Upload fails writing the blob | RustFS down / bucket missing | `docker compose up -d rustfs`; the `rustfs-bootstrap` service creates the bucket |
| Any LLM call hangs or errors in dev | Ollama not running, or model not pulled | `ollama serve`; `ollama pull <model>` |
| Scanned PDF ingests with empty text | `VISION` role is not multimodal | Point `GURU_MODEL_VISION` at a vision model |
| Audio ingestion fails | `asr` extra not installed | `uv sync --extra asr` |
| Video ingestion fails | `ffmpeg`/`ffprobe` not on `PATH` | Install ffmpeg, or set `GURU_FFMPEG_BIN`/`GURU_FFPROBE_BIN` |
| Embedding insert fails on dimension | `EMBED` model dim ≠ `GURU_EMBED_DIM` / column | Align settings + write a migration; re-embed |
| `.env` change has no effect | Settings cached per process | Restart `poe dev` **and** `poe worker` |
| KC tagging returns nothing | Confidence floor too high, or no candidate KCs in scope | Lower `GURU_KC_TAG_MIN_CONFIDENCE`; check the source's subject/topic |
| Sweep row shows `status=failed` | That cell's model/config errored | Inspect the run in MLflow UI; sweeps never abort on one failure |
| `sweep-report` shows nothing | Wrong `--experiment` name | Must match `name:` in the sweep YAML |
| Compiled DSPy artifact seems ignored | Artifact corrupt → silent fallback (by design) | Check logs for `kc_tagging.artifact_load_failed`; recompile |
| A `@broker.task`-decorated function loses `.kiq()` | beartype's import hook rewrites the decorated object | Already solved — apply `broker.task(...)` as a **plain assignment**, not decorator syntax (see the comment in [app/workers/tasks.py](../app/workers/tasks.py)) |

**Reading logs.** Dev logs are human-readable console output (structlog). For machine-parseable
logs set `GURU_LOG_JSON=true`. Raise detail with `GURU_LOG_LEVEL=DEBUG`; set `GURU_DB_ECHO=true` to
see every SQL statement.

---

## Alpha administration and audited sudo

The admin portal supports broad account visits by authenticated administrators. Enable
`GURU_IMPERSONATION_ENABLED=true` explicitly; the default is false and acts as an operational kill
switch. Learner opt-in is not required. A visit requires a reason and expires after
`GURU_IMPERSONATION_TTL_MINUTES` (default: 15). The administrator's own session stays separate from
the borrowed account credential. Authentication checks the current switch, administrator role,
account existence, and session validity, so disabling the capability, removing the role, or deleting
the administrator prevents further use.

`POST /api/v1/admin/impersonate` starts a visit. Administrators can inspect visit history at
`GET /api/v1/admin/impersonations`, end one with
`DELETE /api/v1/admin/impersonations/{impersonation_id}`, and inspect its actions at
`GET /api/v1/admin/impersonations/{impersonation_id}/actions`. History and ending visits remain
available when the capability is disabled.

Each visited-account action records durable intent before the endpoint acts: method, route template,
path resource IDs, creation time, and its visit's actual actor/effective learner/reason. A completed
response records status and completion time. Endpoint rollback, refusals, and server failures do not
erase the intent. An interrupted response stream remains pending for inspection, including a stream
whose middleware emitted a terminal body before raising. Pending intent proves an action started;
it does not establish that every possible mutation completed. Administrator deletion revokes issued
borrowed sessions through cascading session references while preserving historical audit snapshots.

Admin practice and detours use distinct events; admin placement does not seed learner priors.
None changes the learner's measured ability, uncertainty, or FSRS retention schedule. Admin chat messages and replies show **Admin** and
**Reply to admin**, retain actor/action UUID snapshots without foreign keys, and are excluded from
inferred learner profile and memory extraction. Earlier transcripts retain null attribution; no
historical authorship is inferred or backfilled. These controls implement the alpha sudo slice;
remaining private ownership, release hardening, and operational work still apply.

## 10. Cost control

Every LLM call is logged to `llm_calls` with tokens and cost, **tagged by role and model** — this
has been true since Phase 2 and is the substrate the admin portal (Phase 10) will read.

```sql
SELECT role, model, count(*) AS calls,
       sum(input_tokens) AS in_tok, sum(output_tokens) AS out_tok,
       round(sum(cost_usd)::numeric, 4) AS usd
FROM llm_calls GROUP BY role, model ORDER BY calls DESC;
```

Practical guardrails:

- **Dev defaults are entirely local** (Ollama) — you cannot accidentally spend money without editing
  `.env` to point a role at a cloud provider.
- The ⚠️ commands in the README's Evaluate table are the only ones that fan out across many model
  calls. A sweep costs *cells × suite size* calls — check the matrix size before running it.
- Round/iteration caps (`agentic_max_iterations`, `refinement_max_rounds`, `workflow_max_rounds`,
  `reviews_due_item_limit`) exist specifically to bound worst-case calls per request. Raise them
  deliberately.

---

## 11. Identity (S21)

Clerk owns credentials — passwords, recovery mail, verification, and the social providers. Guru
holds none of it. Guru keeps **authorization**: who may enroll at all, who is an administrator,
whose account is suspended, and who looked at whose data.

The split matters when something goes wrong, because it decides who you go and fix:

| Symptom | Whose problem |
| --- | --- |
| "I can't reset my password" | Clerk's. Send them to the sign-in panel's own recovery flow. |
| "It says Guru is invite-only" | Yours. They have no open invitation — see the bootstrap below. |
| "It says my account is suspended" | Yours. Reinstate from the portal. |
| Every sign-in answers 503 | Yours. Clerk is unreachable or `GURU_CLERK_SECRET_KEY` is wrong. |
| Every sign-in answers 401 | Clerk's token is being rejected. Check `GURU_CLERK_JWT_KEY` and the authorized parties. |

A 503 and a 401 are deliberately different answers. A 503 means Guru could not *ask* Clerk about
somebody; a 401 means Clerk answered and the answer was no. If an outage ever starts reporting as
401 you will see every learner signed out at once with nothing to alert on, which is precisely the
failure the split exists to prevent.

### Provisioning a Clerk application

From `frontend/`:

```bash
npx -y clerk@latest init          # creates an application and writes a publishable key
npx -y clerk@latest auth login    # claim it against your own Clerk account
```

`init` produces **temporary keys**. They are fine for trying it out and are not production
credentials — claim the application before you depend on it, or you will lose it.

Then in the Clerk dashboard:

- **Sign-up mode: Restricted.** Guru refuses anyone without an open invitation regardless, but
  leaving Clerk's own sign-up open means strangers can create Clerk users that Guru will then
  turn away — confusing for them and noise for you.
- **Email as a required identifier.** Guru links a Clerk user to a learner by verified address.
  A Clerk user with no verified email cannot be matched to anybody.
- **Social connections (three, which is the free-tier cap): Google, Meta, X.** Development
  instances use Clerk's shared OAuth credentials and work immediately; **production needs your
  own OAuth application per provider**, configured in that provider's console. Apple is
  deliberately excluded: Sign in with Apple requires a paid Apple Developer Program membership
  ($99/year), and it would have been a fourth connection against a cap of three.

### Settings

| Setting | Where the value comes from |
| --- | --- |
| `GURU_CLERK_SECRET_KEY` | Clerk dashboard → API keys. Without it nobody can sign in and production refuses to start. |
| `GURU_CLERK_JWT_KEY` | Clerk dashboard → API keys → JWKS public key, PEM-encoded. With it, token verification touches no network; without it every sign-in is a round trip and a Clerk blip becomes your outage. |
| `GURU_CLERK_AUTHORIZED_PARTIES` | Your app's origins. Checked against the token's `azp` claim. Empty falls back to `GURU_CORS_ORIGINS`; with neither set there is no allowlist at all. |
| `GURU_CLERK_SIGN_UP_URL` | Your frontend's `/sign-up` route — where an invitation link lands. |
| `VITE_CLERK_PUBLISHABLE_KEY` | Clerk dashboard → API keys. Goes in `frontend/.env`. Safe to expose. |

The **secret key never reaches the browser**, and the publishable key is the only Clerk value that
belongs in frontend configuration. Leave the publishable key unset and the frontend builds
perfectly well with no sign-in panel — that is the mode CI, vitest and the browser journeys run in,
and it is a supported state rather than a broken one.

### Bootstrapping an empty deployment

Nobody can invite anybody until there is an administrator, and there is no administrator until
somebody has signed in. So the first invitation is issued from the command line, which is the only
authority that exists before a session does:

```bash
uv run poe invite someone@example.com     # --no-send records it without asking Clerk to deliver
# they sign up through Clerk and land in Guru
uv run poe grant-admin someone@example.com
```

From there that person invites everyone else from the portal's **Who may join** panel.

### Importing existing accounts

If your deployment predates Clerk, its learners have passwords that Guru no longer stores — they
were moved to `legacy_password_digests` by migration `0055`. Clerk accepts an Argon2 digest at
import, so those people keep the password they already have instead of being told to reset one
they never chose to lose.

```bash
uv run poe identity-import            # dry run: prints one line per learner, changes nothing
uv run poe identity-import --apply
```

Read the dry run before applying it. Every learner gets one of three outcomes:

- **create** — Clerk has never seen the address. Imported with the digest if there is one.
- **link** — Clerk already has exactly one user with that address. Linked, not duplicated.
- **skip** — with the reason printed. Two Clerk users share the address (a question only you can
  answer: picking one would hand somebody another person's account), or the learner has no
  address at all, which is normal for the `dev` learner.

Each learner is its own transaction, so a Clerk failure halfway through leaves everyone already
imported linked and committed. **Re-run it** — it resumes rather than starting over, and a second
run over finished work changes nothing.

The holding table empties itself as each digest is accepted. An empty `legacy_password_digests` is
the finished state, not a missing step. Anything left in it after a clean `--apply` belongs to a
learner the run skipped, and the skip reason says why.

### What Guru still enforces itself

Clerk proving who somebody is has never been the same as Guru letting them in.

- **Invitations.** `POST /auth/exchange` refuses anybody without an open invitation, so a valid
  Clerk token is not by itself permission to use Guru. Issued and revoked from the portal or
  `poe invite`; both ends are recorded in `account_actions`.
- **Suspension.** Clerk's free tier has no account ban, so Guru implements it. Suspending ends the
  account's live sessions immediately and refuses new ones — it bites a session that is already
  open, not just the next sign-in. Requires a reason, which goes in the audit record.
- **Audited visits.** Unchanged from §"Alpha administration and audited sudo" above. Clerk's own
  impersonation is capped at 5/month on the free plan, which is why Guru keeps its own.

### Open operating decisions

Two things are deliberately unresolved rather than overlooked:

- **Administrators have no MFA.** Multi-factor authentication is a Clerk paid-plan feature
  (Pro, $25/month). Until then an administrator account is protected by one factor, and the
  audited-visit log is what stands behind it.
- **Production needs a domain.** Clerk's development instances are not production-ready, and the
  social connections need your own OAuth applications before they will work outside development.

---

## 12. Publication review (S25b)

Learners keep their curricula private by default. Sharing one is a request, a human review, and
an immutable copy — never a switch that makes the original public.

### What you are actually deciding

Approving puts a **copy** of the subject into the shared library, where every learner can see it.
It does not touch the author's subject, which stays theirs and stays private. Three things follow
from that and are worth holding in mind while you review:

- **What you see is what ships.** The queue shows the snapshot frozen when the author asked, not
  their subject as it is now. If they have rewritten it since, approving still ships what is on
  your screen. That is deliberate — it is the only way the review means anything.
- **The copy is immutable and anonymous.** Learners are not told who wrote it. The author is
  recorded on the publication for your audit, not for display.
- **Approval cannot be undone, only superseded or withdrawn.** Both unlist; neither deletes, and
  neither removes it from anyone already studying it.

Read the answer keys. They are shown because they are part of what you are approving, and a
plausible-looking question with a wrong key is the failure this review exists to catch.

### Working the queue

The queue lives in the admin portal, under **Waiting for review**, oldest first.

- **Approve and share** — optionally untick individual questions first. Unticked ones are left
  behind and the exclusion is recorded on the publication.
- **Reject** — needs a note. It is what the author sees, and a refusal they cannot act on is one
  they will send again unchanged.
- **Withdraw** (on a published subject) — needs a reason. Unlists it; see below.

### What withdrawal and superseding do, exactly

| State | In the catalog | Reachable by id | For learners with a plan on it |
| --- | --- | --- | --- |
| Published | yes | yes | yes |
| Superseded by a newer version | no | **yes** | **yes, still listed** |
| Withdrawn | no | **yes** | **yes, still listed** |

Reaching an unlisted subject by id is not a leak: it was reviewed as shareable. Removing access
instead would break every lesson plan pointing at it, which is why unlisting is where this stops.
**If a publication turns out to contain something that must not be readable at all, withdrawal is
not the tool** — that is a data-removal job against the copy's rows, and the publication record
names them.

### What learners cannot publish, and why

A subject built from the learner's own uploads can never be published (V03). The flag is set the
moment source material reaches the graph, is never cleared, and there is no override — not in the
portal, not in a request body.

The flag is set from what the server observed, not from anything the browser claims:

- the curriculum generation actually retrieved excerpts from their sources;
- sources were moved into the subject when it was committed;
- a source was uploaded scoped to the subject or one of its topics.

**What the flag does not stop, and where you come in.** An author who deliberately requests a
clean curriculum and then pastes source-derived material in as their own edits evades it. Closing
that would mean the server committing only what it generated, which removes the learner's chance
to edit — the wrong trade. So the flag guards against publishing private material *by accident*,
and your review is the control that does not depend on the author's cooperation. If a submission
looks like it was transcribed out of a textbook, it probably was.

### Where the records are

- `publications` — one row per request: the frozen snapshot, who asked, who decided, the notes,
  the excluded items, and the subject that was created.
- `subjects.publication_id` — on a published copy, the decision that created it.
- `subjects.superseded_by_id`, `withdrawn_at`, `withdrawn_reason` — its later life.

The foreign keys are `SET NULL` and the handles are kept as text, so the record survives the
author closing their account. Closing an account clears the author's half and keeps the
reviewer's: an audit any author can erase is not an audit.

## 13. Concept links (S24)

Two components in different subjects can share a concept name. A shared name only makes them a
**candidate**. It never links anything, and it never moves anyone's estimate.

A link takes two agreements:

1. **An endorsement.** An administrator endorses a pair where both subjects are curated. The
   judge (the `SMART` role) endorses a pair that touches a learner's own subject.
2. **The learner's acceptance.** Each learner who can see both sides accepts or declines for
   themselves, from the *Connections* panel on the Lessons page. They can revoke later.

### What you are actually deciding

Endorsing a curated pair makes it a suggestion to every learner who can see both subjects. The
suggestion carries your reason, which is the only thing the learner reads before deciding.
Endorsing does not link the pair for anyone. The learner accepts or declines it.

Endorse only when an answer that shows understanding of one component would also show
understanding of the other. Similar names are not enough.

What a learner's acceptance does:

- **The head start is provisional.** It is taken from their estimate on the other side, with
  the uncertainty raised to at least `transfer_uncertainty_floor` (0.6). It sets where practice
  starts, not the measured estimate mastery reads.
- **It must be confirmed.** It does not count as mastered until they pass
  `transfer_confirm_passes` (2) different questions on it unaided.
- **It is checked, not taught.** In guided practice, a component with a head start gets a
  question before any explanation.
- **Nothing else changes.** Their evidence on the source side is never touched.

A wrong endorsement therefore costs a learner a few questions, not a false mastery claim. It is
still a claim made in the product's name, so write a reason you would stand behind.

### Working the queue

- **Where:** the admin portal, under **Concept links**.
- **Order:** undecided pairs first. Opening the queue also picks up any new curated candidates.
- **Endorse / Reject:** both need a reason.
- **A verdict is final.** A second verdict on the same pair gets a 409.
- **Withdraw endorsement:** an endorsed pair can be withdrawn once, with a reason. It stops
  being a suggestion and is no longer in effect for anyone. Each learner who accepted it loses
  the head start only where they have not answered on it yet; where they have, the estimate
  rests on those answers and stands. Another link still in effect can take over the head start.
  A withdrawn pair cannot be endorsed again.

### The judge

- **When it runs:** a queued job (`judge_concept_links_task`), started when a learner commits a
  subject. It judges that learner's candidates that have no verdict yet. It does not run on a
  schedule.
- **What it reads:** only names and structure from subjects the learner can already see. That is
  the component, its topic and subject, and the names of its direct prerequisites and dependents.
- **Rejections:** a rejection is final for that pair and is never shown to the learner.
- **Failures:** a failure (timeout, unreadable reply, provider down) leaves the pair unjudged for
  the next commit. It is never recorded as a rejection.
- **Cost:** each call is logged with its cost like any other model call.
- **If the queue is down:** committing a subject still succeeds, and the pairs wait for that
  learner's next commit.

### Where the records are

- `concept_links`: one row per pair, with the verdict and its reason.
  - `endorsed_by` is `admin` or `judge`.
  - For an administrator's verdict, `decided_by_admin_id` records who made it and `decided_at`
    records when.
- `concept_link_decisions`: each learner's accept, decline or revoke.
- `learner_kc_state.transferred_from_kc_id`, `transferred_at` and `transfer_confirmed_at`:
  which component a head start came from, and whether it has been confirmed.
- `learning_events`: a `transfer_seed` event for each head start, and `transfer_revoked` when
  one is withdrawn.

## 14. Jev turn read (S78, S81–S83)

Jev (TypeSafe's System One model) answers typed questions about a learner's turn. It never
writes text. Two questions exist, each with its own switch:

| Question | Stands in front of | Live effect when confident |
| --- | --- | --- |
| `intent` | the FAST answer-intent gate | its label is used; the FAST call is skipped |
| `fully_correct` | the SMART rubric grader | the answer is graded 1.0 (`method: "decision"`); the SMART call is skipped |

Jev never fails an answer: anything short of a confident pass is graded by SMART as before.

**Switching a question on.** In `.env`, with `GURU_TYPESAFE_API_KEY` set:

    GURU_DECISION_INTENT_MODE=shadow
    GURU_DECISION_FULLY_CORRECT_MODE=shadow

and restart. A mode that is on with an empty key refuses to start. In `shadow`, Jev is asked on
every eligible turn and today's model still decides; both answers land in `decision_calls`.

**Reading the report.** `uv run poe decision-report [--since YYYY-MM-DD] [--examples N]`.

- `fully_correct`: read **FALSE PASSES** first. Each is an answer Jev was confident was fully
  correct that SMART failed. Live, each would have written wrong mastery evidence. Do not switch
  this question live while the count is above zero at the chosen threshold.
- `intent`: read "would have graded a non-answer" and "would have dropped a real attempt"
  before overall agreement. Those are the two ways a confident disagreement hurts a learner.
- Savings are priced at the mean FAST/SMART call in `llm_calls`. The SMART figure is rough,
  because grading calls and tutor turns share the role.
- A retried chat turn re-runs the intent gate on every retry (as the FAST gate always has), so
  it can add an `intent` row each time; a direct-submission retry replays the recorded grade
  and never reaches the grader, so it asks Jev nothing.

**Going live.** Set the question's mode to `live`, and optionally raise
`GURU_DECISION_<QUESTION>_THRESHOLD` (default 0.9) to what the report supports, then restart.
Rows keep flowing, so the report stays current. A live question that isn't confident, fails, or
misses `GURU_DECISION_LIVE_DEADLINE_MS` (default 800) falls back to today's path.

**Rolling back.** Set the mode to `off` (or `shadow`) and restart. Nothing else changes.

**Before anyone but the founder uses Guru.** Every eligible turn's question and reply go to
TypeSafe. The open data-handling questions in `docs/jev-capabilities.md` ("Data handling and
unresolved questions") must be resolved before another learner is invited: agreement,
retention, deletion, and ZDR eligibility. This precondition is recorded here and in the
tracker (S80), not enforced in code.

**Where things are.**
- Client: `app/llm/decisions.py`, the only importer of `typesafe_sdk`.
- Questions: `app/learning/turn_read.py`.
- Modes: `app/services/decisions.py`.
- Rows: `decision_calls`.
- Smoke test: `GURU_JEV_SMOKE=1 uv run pytest tests/test_decisions_live.py -v -s`. It is paid,
  so run it only on purpose.

## 15. Reindexing sources (S29, S50)

A chunk records the embedding space and the pipeline version that wrote it. `uv run poe reindex`
compares both against the running configuration and lists what is stale; it changes nothing
without `--apply`.

1. `uv run poe reindex` — dry run. Read the four groups: re-embed (the embedding model changed),
   re-extract (`PIPELINE_VERSION` in `app/rag/pipeline.py` was bumped), scope repair (legacy
   subject/topic tags that disagree with the graph), and stranded duplicates (a text duplicate
   whose original was deleted, moved, failed or emptied — S77).
2. `uv run poe reindex --apply [--limit N]` — re-embeds in place, repairs scope, and releases
   stranded duplicates (and any a scope repair strands) to re-ingest from their own files;
   releasing is not counted against `--limit`. Re-embedding keeps chunk ids, so every
   citation keeps resolving. Costs one embed per chunk; the dry run's chunk
   count is the bill. Interrupting is safe: run it again and it continues.
3. `uv run poe reindex --apply --reextract [--limit N]` — also re-ingests sources whose
   extraction is stale, through the normal ingestion queue. This gives their chunks new ids;
   chunks something cites are kept as "earlier version" history (S29), the rest are deleted.

Bump `PIPELINE_VERSION` whenever a change to extraction or chunking changes chunk text. Do not
bump it for changes that only affect tagging or metadata.

`PIPELINE_VERSION` 2 is structure-aware chunking (S27): long code blocks, pipe tables and
display math are no longer cut mid-block. Every source ingested before it is listed under
re-extract; run `uv run poe reindex --apply --reextract` when ready. The reconcile sweep
(`uv run poe reconcile-ingestion`) also releases stranded duplicates and reports them as
`recovered`.

## 16. Account deletion and retention (S61)

Deleting an account is a state, then an erase (V12).

1. **Request.** `DELETE /api/v1/me` sets `learners.deletion_requested_at` and
   `deletion_due_at` (now + `GURU_ACCOUNT_RECOVERY_DAYS`, default 7) and revokes every session.
   Repeating it keeps the due date. `?now=true` erases in the same call.
2. **Pending.** Signing in again works, but every route answers 403
   `{"code": "deletion_pending"}` except the recovery routes: `/auth/me`, `/auth/logout(-all)`,
   `GET /me/deletion`, `POST /me/deletion/restore`, `POST /me/deletion/erase`, `GET /me/export`,
   `GET /me/export/files` and `GET /me/export/sources/{id}/file`. The app shows the recovery screen. An administrator's
   visit is gated the same way, and a pending administrator loses the admin and ops routes (no
   impersonation during the window). A suspended account is still refused at sign-in.
3. **Erase.** The worker erases each account past its due date: every store per `RETENTION`
   (`GET /api/v1/me/retention`), then the identity provider's user (Clerk; "not found" counts as
   done).

Worker loops (interval 0 disables one):

| Loop | Setting | Default | Does |
| --- | --- | --- | --- |
| Erase due accounts | `GURU_ACCOUNT_ERASE_INTERVAL_SECONDS` | 300 | Erases accounts whose `deletion_due_at` has passed; re-reads each under a row lock, so a restore wins. |
| Retry erasures | `GURU_ERASURE_RETRY_INTERVAL_SECONDS` | 300 | Retries `pending_erasures` rows that are due. |
| Expire diagnostics | `GURU_DIAGNOSTIC_EXPIRY_INTERVAL_SECONDS` | 3600 | Past `GURU_DIAGNOSTIC_RETENTION_DAYS` (default 30): drops learner and conversation ids from `llm_calls` and `decision_calls`, deletes finished turns, and deletes alert history except each alert's newest row. |

**Pending erasures.** A blob key the object store refused, or a provider user it could not
delete, becomes a `pending_erasures` row (`kind` = `blob` | `identity`, `target`, `attempts`,
`last_error`, `next_attempt_at`). It names no learner, so it outlives the account. Each failure
backs off `min(2^attempts minutes, 1 day)`; a success deletes the row. A blob someone has
uploaded again since is left in place and the row is dropped. Deleting a single source queues
its file the same way.

**`erasures_stuck`** fires while any row has `attempts >= GURU_ALERT_STUCK_ERASURE_ATTEMPTS`
(default 10). Read the row's `last_error`:

```sql
SELECT kind, target, attempts, last_error, next_attempt_at FROM pending_erasures
ORDER BY attempts DESC;
```

Fix the store or provider credentials; the next retry clears it. Never delete a row by hand
unless the object is confirmed gone.

**Backups.** `GURU_DIAGNOSTIC_RETENTION_DAYS` is also the target window for backups once workstream 7
creates them: a backup older than it can still hold an erased account.

Learning history, notes, memories, sources, content and audit records are never expired; they
live until the account is deleted.

### Paused practice and negotiations (S17)

Checkpoint threads are erased with their conversation, onboarding session or account; an erase
the checkpointer refuses (volatile process, database error) becomes a `pending_erasures` row of
kind `checkpoint`, retried by the worker, which always opens its own checkpointer. The worker's
purge also expires onboarding sessions idle for `checkpoint_retention_days` and sweeps threads
whose owner no longer exists (`checkpoints.orphans_swept`). It never prunes a conversation with
a turn running. After a deploy that changes a graph, paused state from the old shape is dropped
on first resume (`checkpointer.incompatible_dropped`); bump `WORKFLOW_GRAPH_VERSION` /
`REFINEMENT_GRAPH_VERSION` when `tests/test_graph_versions.py` says so.

## 17. Refresh scheduling (S43)

Memory write-back and profile refresh run on their own when things go quiet.

- **The sweep.** Every `GURU_REFRESH_POLL_INTERVAL_SECONDS` (default 300; `0` turns it off) the
  worker claims up to `GURU_REFRESH_BATCH_SIZE` (50) of each, oldest first:
  - conversations with learner messages newer than `memory_watermark` and no message for
    `GURU_MEMORY_QUIET_MINUTES` (20) → `memory_write_back_task`;
  - learners whose newest graded answer or own message is newer than
    `learner_profiles.evidence_watermark` and at least 20 minutes old → `profile_refresh_task`.
  Paused memory (`learners.remember_conversations = false`), archived conversations, and
  accounts pending deletion or suspended are skipped. Administrator messages never make
  anything due.
- **Backlogs catch up by themselves.** "Due" is read from the data on every pass, so after a
  worker outage the next passes work through what is owed, 50 at a time.
- **Claims.** `conversations.memory_attempted_at` / `learner_profiles.refresh_attempted_at` are
  set when a pass queues the work and cleared when it succeeds. A failed item is retried after
  `GURU_REFRESH_RETRY_MINUTES` (60), not every pass.
- **Cost.** The profile reads the newest `GURU_PROFILE_EVENT_WINDOW` (2000) events and
  `GURU_PROFILE_MESSAGE_WINDOW` (500) messages. A model-backed dimension whose input
  fingerprint (`profile_dimensions.input_fingerprint`) is unchanged keeps its value with no call.
- **Forcing one learner.** As that learner, `POST /api/v1/profile/refresh?force=true` ignores the
  watermark and the fingerprints (use it after changing an estimator).
- **`refresh_stuck`.** Something has been due for over `GURU_REFRESH_STUCK_HOURS` (6). Check the
  worker is running and the interval is not 0, then read `learner_profiles.last_error` and the
  `memory.write_back_failed` log lines (conversation id only, never content).
- **Pausing memory** is the learner's choice (Account → Preferences). No new memories are
  saved, by the sweep or on request (the write-back endpoint answers 409 `memory_paused`), and
  resuming moves every conversation's `memory_watermark` to its newest message, so nothing said
  while paused is ever extracted. Existing memories stay in use until forgotten. The profile
  stops reading message text too (O07): the dimensions marked `reads_messages` (interests,
  writing complexity) keep their last value and show as paused, a message alone makes no
  refresh due, and resuming sets `learners.profile_messages_since` so nothing typed during the
  pause is read. Answer-based dimensions keep refreshing.

## 18. Spend limits (S47, S48)

Every model call is recorded and admitted by `LLMClient` itself; no service logs a call by hand.

- **The record.** Before a call, a `pending` row in `llm_calls` carrying a reserved estimate
  (input ≈ characters ÷ 4, output = `max_tokens`, cost from the price table; `estimated = true`).
  After it, the row is settled: `ok` with the provider's numbers; `failed` with `error_kind` (the
  exception's class name, never its message) and the input estimate kept, since the provider may
  have charged; `partial` for a stream closed before its last chunk, output estimated from the
  text delivered. Each row names its `feature` (the service that paid, e.g. `chat_turn`,
  `practice_grading`, `ingestion`, `profile_refresh`), the `request_id` of the API request that
  made it, a `prompt_hash` of the system prompt and `app_version` (`GURU_APP_VERSION`, default
  `dev` — set it per release so a change in cost or quality can be tied to one). A failed
  accounting write is logged `llm.call_not_recorded` and never fails the call.
- **Learner caps.** `GURU_LEARNER_DAILY_COST_USD_LIMIT` (5.0) and `GURU_LEARNER_DAILY_TOKEN_LIMIT`
  (2,000,000), over the trailing 24 hours, `0` disabling either. Exact under concurrency:
  admission and the pending row are one transaction holding an advisory lock on the learner, so
  parallel calls see each other's reservations. A reservation counts at `max_tokens`, so a
  learner near the cap can be refused a call that would in fact have been short. Calls during
  an administrator's visit count against the visited learner.
- **Deployment ceiling.** `GURU_SPEND_BUDGET_USD` over `GURU_SPEND_WINDOW_HOURS` (24), unset
  meaning no ceiling. At 100% every paid call is refused. The total is cached per process for
  `GURU_SPEND_GUARD_CACHE_SECONDS` (30), so the ceiling can be overshot by what is spent within
  that long — a soft edge; the learner caps have none.
- **Background work yields first.** Memory write-back, profile refresh, concept-link judging and
  reindex stop at 90% of either learner cap and of the deployment budget; the refresh sweep
  claims nothing while the deployment is past 90%. A learner's own turns continue.
- **What a refusal looks like.** API routes answer 429
  `{"detail": {"code": "budget_exceeded", "scope": "learner"|"deployment", "message": …}}`; a
  turn refused part-way ends with an error event carrying the same message and the turn is
  marked failed, so it can be retried; a refused upload fails with the message as its error; a
  refused background task logs `budget.deferred task=…` at info and keeps its claim, so the sweep
  retries it later.
- **Deadlines and Stop.** A streamed chat or onboarding turn runs for at most
  `GURU_TURN_DEADLINE_SECONDS` (120); past it the text so far is saved with
  `messages.interrupted = 'timed_out'`, the cut-off call settles `partial`, and the turn is
  `failed` with error `deadline`. Any other request answers 504 `deadline_exceeded` if it has not
  started responding within `GURU_REQUEST_DEADLINE_SECONDS` (180). A learner's Stop
  (`POST /api/v1/conversations/{id}/turns/{turn_id}/stop`) ends the turn the same way with
  `interrupted = 'stopped'` and turn status `stopped`; it reaches another process as a Postgres
  `NOTIFY turn_stop` carrying only the turn id. Both limits are uncalibrated (S18).
- **Provider failures (S49).** After the SDK's own retries (`GURU_LLM_MAX_RETRIES`), a 429 is
  `provider_busy` and a 5xx, 529 overload, connection error or timeout is `provider_down`
  (`app/llm/providers/failure.py`); anything else — a bad key, a bad request — stays an error
  and a 500. A route answers 503 `{"detail": {"code", "message", "retry_after"}}` with
  `Retry-After` when busy (the provider's own wait, else `GURU_PROVIDER_RETRY_AFTER_SECONDS`,
  20, uncalibrated — S18); a turn ends with that error, keeps no partial reply, and is `failed`
  with the code, so the same `client_turn_id` regenerates; background work logs
  `provider.deferred task=…` and the sweep retries; an ingestion stays retryable with the
  message as its error. Spend rows record `error_kind` `provider_busy`/`provider_down`, so
  outages count apart from bugs.
- **Reading it.** `/api/v1/ops/spend` and the Admin page break cost down by role, model and
  feature, with counts of failed, partial and estimated calls. Estimated rows carry their
  reservation, not the provider's numbers. Rows written before this change have feature
  `legacy`; an `unattributed` row is a call reached through a path no service named — fix it
  with `@metered(...)` on that service's entry function (`app/llm/attribution.py`).
- **`calls_pending_stale`.** A row still `pending` after 15 minutes: a process died mid-call.
  Check for app and worker restarts. The row keeps counting at its estimate until it leaves the
  window; nothing needs cleaning up.

## 19. Grading provenance and re-grading (S56)

Every graded answer says what it was measured against, so a past grade can be audited and a
change to the grading prompt or model can be measured against real answers before it ships.

- **The `grading` block.** Every `observation`, `self_report` and `admin_observation` event
  written from `answer_item` (event schema v5) carries `payload["grading"]`: `grader` (`auto`
  for deterministic grading, `self` for a flashcard rating, `rubric` for the rubric model,
  `jev` for a live Jev pass that skipped it), the SHA-256 of the `item`, `rubric` and `prompt`
  snapshots it used (`rubric`/`prompt` null where they do not apply), `model` as
  `provider:model` (rubric grades only) and `app_version`.
- **Reading a snapshot.** `SELECT kind, content FROM grading_snapshots WHERE learner_id = …
  AND sha256 = …`. The item snapshot holds type, stem, answer key, difficulty and the
  components graded; the rubric snapshot holds the criteria and the one component they were
  applied to; the prompt snapshot holds the system prompt sent and `template_version`.
  Snapshots are per learner, written once, and survive deleting the item or rubric; they go
  with the account (export includes them, erasure cascades).
- **When to bump `TEMPLATE_VERSION`.** `rubric_grading.TEMPLATE_VERSION` versions
  `_build_prompt`, the code that turns question, rubric, components and response into the
  user message. Bump it with any change there: the system prompt is stored, the template is
  not, so a re-grade under a recorded prompt still builds its message with today's code.
- **`uv run poe regrade`.** Selects graded attempts from the last `--since` days (default 7),
  optionally one `--learner` or `--subject`, at most `--limit` (200), one per attempt. A dry
  run (the default) prints how many are re-gradable by grader, how many are not, and the
  estimated cost. `--run` re-grades them: auto grades with the deterministic grader (free),
  rubric and Jev grades with the rubric model — `--prompt current` (default) or `recorded`
  for the snapshot's system prompt, `--model provider:model` to swap the grader. It prints and
  writes to `--out` (default `regrade-report.json`): agreement on `correct`, the mean absolute
  score difference, the per-component mean difference where both sides scored components, the
  same agreement and difference per recorded grader (read the `rubric` and `jev` lines to judge
  a prompt or model: free `auto` re-grades almost always agree and would flatter a pooled
  number), and the ten largest disagreements by event id. No learner text is in the report.
- **Cost and limits.** `--run` makes paid calls, attributed to feature `regrade` with no
  learner: they count against the deployment ceiling (§18), never a learner's cap, and as
  background work they are refused from 90% of it, leaving the rest to learners. A refused or
  failed call is counted `failed` and the run continues.
- **Never corrective.** A re-grade changes no score, event or mastery state.
- **"Not re-gradable".** The event was written before schema v5 (no `grading` block; nothing
  is backfilled), has no stored response, or a snapshot it names is gone (erased with the
  account). Self-ratings are not selected at all: there is nothing to re-judge.

## 20. Performance against a long history (S62)

`uv run poe perf-report` seeds `guru_perf` (its own database) with a power user — five times a
year of daily use — and twenty ordinary learners, then times every hot path in
`tests/perf/paths.py` in process: p50, p95, max, statements, rows, and each path's slowest
statements. A path whose p95 is over 250 ms is marked. The first seed takes about 17 minutes
and is reused after; `--reseed` rebuilds it, `--runs N` changes the sample (30 by default),
`--json PATH` saves results to compare. The table is on stdout; warnings go to stderr.

It is a report, not a gate. The gate is `tests/test_history_budgets.py` in `poe check`: every
path's statements and rows at four times the history must not exceed the small history's plus
two. A path known to grow is a strict xfail naming its cause until it is fixed. A new hot path
belongs in `tests/perf/paths.py`, which puts it under both.

The conversation and source lists are pages (`limit`, `before`; 50/200 and 100/500); a
conversation opens by id (`GET /conversations/{id}`).

Retention and transfer checks start from four columns on `learner_kc_state`
(`unaided_last_at`, `retention_shown_at`, `setting_transfer_at`, `evidence_marked_at`), written
from `kc_evidence` whenever a judged answer lands. A row with `evidence_marked_at` NULL is
recomputed on the next due read, which is how rows from before migration 0077 fill in. After
changing `retention_min_days` or the transfer setting catalogue, clear them so they are
recomputed: `UPDATE learner_kc_state SET evidence_marked_at = NULL` (add `WHERE learner_id = …`
to do one learner), then run `uv run python -m app.learning.mastery mark-evidence`, which fills
every unmarked row and commits per learner. `poe db-upgrade` and the compose migrate step run it
after every migration. A due read also fills a missing row, but a GET never commits, so without
the command a learner would pay a full-history read on every queue load.

## 21. Accessibility gate (S53)

- `npm run e2e` runs every browser journey at 1280×800 and runs `e2e/a11y.spec.ts` again at
  390×844. Each main screen — chat, practice, the wizard, the library, admin, and the phone
  drawer, question sheet and menu — is scanned by axe (`e2e/a11y.ts`) for WCAG 2.1 A/AA once
  animations have settled.
- A failure lists `rule-id (impact): help` and, per element, the selector and what is wrong
  (for contrast: the two colours and the ratio). Look the rule up at
  `https://dequeuniversity.com/rules/axe/4.13/<rule-id>`, fix the markup or the theme token, and
  add a unit test when the fix is in a component's markup.
- Only `serious` and `critical` fail the run. Before a release, pass over chat and practice
  with a real screen reader (VoiceOver on macOS: ⌘F5); the scan cannot hear what is announced.
- Run the journeys keyless, as CI does: `VITE_CLERK_PUBLISHABLE_KEY= npm run e2e`. A Clerk key in
  `frontend/.env.local` builds a bundle whose session watcher ends the journeys' dev-login.
- Layout has one breakpoint, `WIDE_QUERY` (1024 px) in `src/hooks/useMediaQuery.ts`. Below it
  side panels are native modal sheets (`src/components/layout/SidePanel.tsx`), so focus, Escape
  and the backdrop come from the browser. Body text below `text-base-content/70` does not meet
  4.5:1 on the light theme; use 70 or more for anything a learner reads.

## 22. Founder-labelled evaluation (S59)

Turns the founder's own use into labelled evaluation examples, and measures the models'
decisions against those labels — offline. Four areas: **grading** (the band of a graded
answer), **diagnosis** (the failure kind on a failed component), **intent** (what the practice
gate decided a reply did) and **source support** (whether a grounded reply is supported by the
passages it cited).

1. **Mark an account eligible.** Only eligible accounts are sampled, and only theirs have their
   practice intent recorded (`intent_records`):

   ```bash
   uv run poe eval-eligible you@example.com          # --revoke stops new sampling
   ```

   Revoking keeps examples already drawn. Erasing the account deletes them with it.
2. **Draw and label** in the admin portal, under *Review examples*: pick an area, **Draw 10**
   (grading draws are spread across fail / partial / pass), then label each example. The model's
   decision is **not shown until your label is saved** — the route that serves an unlabelled
   example has no decision field — so the figures measure agreement, not deference. Each
   example is a frozen copy: later edits to the source do not change it. A mis-click is fixed
   with **Change label**, there or later under *Labelled*.
3. **Read the report:**

   ```bash
   uv run poe label-report                     # recorded decisions vs your labels
   uv run poe label-report --replay            # also today's prompts on the frozen inputs
   uv run poe label-report --replay --injection  # plus the 20 planted-instruction cases
   ```

   Grading compares bands (fail < 0.4 ≤ partial < 0.8 ≤ pass — the report's convention, not
   the product's). Source support is labelled supported / partly / unsupported and read as a
   table against the reply's coverage label — chiefly, how many "cited" replies you judged
   supported — not as agreement, since the coverage label is a rule. Every figure shows its
   `n`; below 20 it says **too few to read**. There is no pass mark: setting thresholds is
   S18's decision.
4. **Export** a labelled set (traceable by example and source id, git-ignored):

   ```bash
   uv run poe eval-export grading   # → tests/eval/datasets/private/grading.jsonl
   ```

**Nothing here pays by accident.** `--replay` refuses to start unless every model role it needs
is on `ollama` or the stand-in; `--allow-paid` is the only way past, and it is an evaluation
run under the usual rules. Source support has no replay: its decision is a rule, not a prompt.

An exported file is outside the reach of account erasure: when an eligible account is deleted,
delete its area files under `tests/eval/datasets/private/` or export again.

`uv run poe extraction-report --fixtures <dir>` measures a folder of `.txt`/`.md` files the way
it measures the corpus; real-document fixtures (equations, tables, code) belong to S27.

## 23. Searching for a component's sources (W6)

Off until a model is named for it:

```bash
GURU_MODEL_SEARCH=openrouter:anthropic/claude-haiku-4.5   # needs GURU_OPENROUTER_API_KEY
```

Only OpenRouter can serve it; the app refuses to start on any other provider. One search runs in
the worker for each branch when it is mapped, and again when the learner presses *Search again*
on the subject page. A search costs $0.007 plus tokens, is recorded in `llm_calls` under the
`search` role, and counts against the learner's daily cap. It sends the subject, topic and
component names, never the goal, the learner's answers or their files.

- **`topics.sourcing`** says where a search got to: `pending`, `done`, `failed` or `off` (no
  model named). `failed` is not retried by itself; the learner can search again.
- **Which sites count** is `REFERENCE_SITES` and `TRUSTED_SITES` in `app/learning/sourcing.py`.
  A site on neither list is the wider web, unless its domain is academic or governmental.
- **With search off**, components in new subjects stay *model knowledge only* until the learner
  adds material about them, so they are taught but never called mastered.
- **OpenRouter marks the `web` plugin used here as deprecated** in favour of a tool the model
  calls when it likes. We keep the plugin because it makes exactly one search per request. If
  OpenRouter removes it, `OpenAICompatProvider.search` is the only place to change.
