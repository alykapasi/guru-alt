# Guru — Technical Design

> **Status:** Living engineering supplement to [MASTERPLAN.md](./MASTERPLAN.md) (the *what & why*)
> and [ROADMAP.md](./ROADMAP.md) (the *order*). This document is the *how*: concrete interfaces,
> data model, the LLM stack, orchestration, ingestion, and the learning engine. Code sketches are
> **illustrative** — they fix intent and shape, not final signatures. When an approach here changes,
> update this file alongside the code.

---

## 1. Stack & Conventions

- **Language/runtime:** Python 3.13, managed by **uv**.
- **Web:** FastAPI (async), Uvicorn, SSE for streaming.
- **Data:** PostgreSQL (pgvector HNSW, pg_trgm/GIN, tsvector); SQLAlchemy 2.0 async over `asyncpg`;
  Alembic migrations.
- **Types:** Pydantic v2 at boundaries; **ty** (static) + **beartype** (runtime, dev/test via
  `beartype.claw` on first-party packages only — third-party LLM libs are excluded to avoid friction).
- **Quality:** ruff (lint+format), pytest (+pytest-asyncio), orchestrated by **poethepoet**.
  `poe check` = lint + type-check + test is the green gate every phase must pass.
- **Config:** `pydantic-settings`, env-profiled (`dev` / `test` / `prod`); secrets from env, never
  committed. `.env.example` documents every key.

**Layering rule:** `api → services → (llm | rag | agent | memory | learning) → models/db`. Routers
stay thin; no router or service ever imports a provider SDK directly — all model access goes through
`app/llm`. Business logic never imports FastAPI.

---

## 2. Module Layout

```text
app/
  core/        config, async engine/session, logging, deps, identity seam (Clerk + fake),
               session/auth resolution, release-readiness gate, beartype claw
  api/v1/      routers (thin); SSE endpoints
  schemas/     Pydantic request/response
  models/      SQLAlchemy ORM
  services/    orchestration of the modules below into use-cases
  llm/         provider abstraction, model-role registry, providers, cost accounting
  prompts/     DSPy modules/signatures + the interactive refinement gate
  agent/       LangGraph graphs (tutoring, lesson-gen, grading, content-assembly), tools
  rag/         ingestion adapters, normalization, chunking, embedding, hybrid retrieval
  memory/      per-learner long-term memory + summarization + write-back
  learning/    knowledge graph, KnowledgeTracer, aggregation, FSRS, learner profile,
               lesson-plan policy, assessment+grading, content generation/assembly, analytics
  workers/     background tasks (taskiq/arq) entrypoints
db/migrations/ Alembic
tests/         unit (FakeProvider) + integration (Ollama, test DB) + eval
```

---

## 3. LLM Stack

### 3.1 Provider abstraction

A minimal, provider-agnostic surface. Everything else builds on it.

```python
class LLMProvider(Protocol):
    async def complete(self, req: ChatRequest) -> ChatResponse: ...
    async def stream(self, req: ChatRequest) -> AsyncIterator[ChatChunk]: ...
    async def embed(self, texts: list[str], *, model: str) -> list[Vector]: ...
    # tool-calling is expressed in ChatRequest.tools / ChatResponse.tool_calls
```

`ChatRequest`/`ChatResponse` use **one unified message + tool schema** (role, content parts incl.
images for vision, tool calls/results, usage). Providers translate to/from their native formats so no
provider shape leaks upward.

**Providers:** `OllamaProvider` (local dev), `OpenRouterProvider` (OpenAI-compatible; first prod
integration), `AnthropicProvider` (direct), later `Bedrock/Vertex/Azure`; `FakeProvider` (scripted,
deterministic, offline) for unit tests.

### 3.2 Model-role registry (roles, not models)

Application code asks for a **role**, never a model name.

```python
class ModelRole(StrEnum):
    FAST = "fast"      # tagging, routing, classification, the refinement gate
    SMART = "smart"    # tutoring, grading, most generation
    GENIUS = "genius"  # hard reasoning, curriculum/graph synthesis
    EMBED = "embed"    # vectorization

# registry.client_for(ModelRole.SMART) -> a ready client bound to the env's (provider, model)
```

The role→`(provider, model, params)` mapping is **config, per environment**:

| Role | dev/test | prod (example) |
| ---- | -------- | -------------- |
| `FAST` | Ollama `gemma`/`qwen` (local) | cheap OSS / `claude-haiku-4-5` |
| `SMART` | OpenRouter cheap mid-model | `claude-sonnet-4-6` |
| `GENIUS` | OpenRouter cheap (sparingly) | `claude-opus-4-8` |
| `EMBED` | local embed (e.g. via Ollama) | cloud embeddings |

Rationale recap: tests are token-heavy, so dev runs `FAST` locally on Ollama for free and routes
`SMART`/`GENIUS` to a cheap cloud model (100B-class models don't run usefully on a laptop). Swapping
any model is a config edit — zero code change. Concrete names above (`gemma`, `qwen`, etc.) are
placeholders set in config.

### 3.3 LangGraph compatibility & cost

LangGraph nodes consume models **by role through our existing `LLMClient`** — our client
*is* the adapter; we do not introduce LangChain chat models. Nodes are plain async functions
that call `llm.stream(ModelRole.SMART, …)` / `llm.complete(…)`, so graphs stay
provider-agnostic and there is a single model abstraction. Token streaming is surfaced with
LangGraph's **custom stream writer** (`get_stream_writer()`; `stream_mode="custom"`), not
`stream_mode="messages"`. Every call records `usage` + computed cost, tagged by `(role,
model, request_id, graph_node)`, into a `llm_calls` log → cost dashboards.

---

## 4. Orchestration (LangGraph)

LangGraph is the substrate for any multi-step LLM flow. Each flow is a typed **state graph** with
nodes (LLM calls, tools, retrieval, tracer updates), conditional edges (branch/retry), and
checkpointing for **human-in-the-loop (HITL)** interrupts.

**Core graphs:**

- **Tutoring turn** — refine? → retrieve context (RAG + memory) → generate (SMART) → stream → extract
  observations → update tracer → persist.
- **Interactive refinement gate** (§5.1) — HITL loop that co-constructs the goal/prompt.
- **Lesson generation** — objectives → prerequisite-ordered KCs (GENIUS for synthesis) → assemble
  content blocks → personalize framing.
- **Grading** — item + response → auto-grade or LLM rubric-grade → graded observation → tracer.
- **Content assembly** — fetch reusable KC blocks → re-sequence/scaffold/re-frame for the learner.

**State & persistence:** graph state must be checkpoint-serializable (for HITL interrupts),
so the `AsyncSession` never lives in state — turn persistence (user/assistant messages,
`LLMCall`) is orchestrated in a thin service wrapper (`run_tutor_turn`) around the graph.
Nodes that need the session later (e.g. tracer-update) receive it via LangGraph runtime
context, not state.

**Streaming:** node token streams are surfaced over **SSE** to the client; HITL interrupts surface as
events the client answers, resuming the graph from its checkpoint.

**Introduction timing:** Phases 2–3 use direct registry calls behind the same service seams; graphs
are introduced in Phase 5 when genuine branching/HITL/workflows appear (avoids premature LangGraph
ceremony, honors YAGNI).

---

## 5. Prompt Quality

Two distinct layers — keep them separate.

### 5.1 Interactive refinement gate (runtime, HITL)

The learner rarely supplies the optimal prompt. The gate is a LangGraph subgraph that **loops with
the learner until they are satisfied**, then commits to (potentially expensive) generation:

```text
extract intent ─▶ propose refined goal/prompt ─▶ ask learner ──satisfied?──▶ commit
       ▲                                              │ no
       └──────────── incorporate feedback ◀───────────┘
```

It runs on `FAST`/`SMART`, captures ambiguities, adds pedagogical framing, and records the agreed
goal. Pedagogically it doubles as a placement/metacognition signal (what the learner thinks they want
vs. what they need). Exit conditions: explicit learner acceptance, or a max-rounds fallback.

### 5.2 DSPy (offline optimization)

DSPy treats our LLM steps as **modules with signatures** and **compiles** their prompts/few-shots
against eval metrics + datasets (drawn from the KC-tagged event log). It optimizes our own modules —
grading, the refinement gate, content generation — and we deploy the compiled prompts. It is a
build/optimization-time tool, gated by eval deltas (Phase 8), not a runtime dependency on the hot
path.

---

## 6. RAG & Multimodal Ingestion

### 6.1 Ingestion pipeline

All sources converge on one pipeline, run as background jobs (§9):

```text
source ─▶ adapter (extract) ─▶ normalize ─▶ chunk ─▶ embed (EMBED) ─▶ store (pgvector + provenance)
```

**Source adapters:**

| Source | Approach |
| ------ | -------- |
| PDF / DOCX / PPTX / XLSX / TXT | text+structure extraction (e.g. PyMuPDF, python-docx/pptx, openpyxl; `unstructured`/`docling` as umbrella) |
| Handwritten / scanned notes | **vision-LLM OCR** (best on handwriting); printed text may fall back to Tesseract |
| Audio / video | **ASR** (Whisper / faster-whisper); video → demux audio (+ optional keyframes for slides) |
| Public weblinks | Disabled in v0, including explicit URL imports and tutor web tools. Existing stored material remains readable. |

The URL compatibility endpoint and retry path return 403. Creation services reject URL sources,
and workers mark legacy queued URL jobs terminally failed before extraction while preserving stored
blobs/chunks. File deduplication cannot reuse legacy URL sources. The tutor registers only internal
material search, and rendered Markdown suppresses automatic external image requests.

Every chunk carries **provenance** (source id, locator — page/timestamp/url, extraction method,
confidence) for citations and the privacy/compliance gate.

### 6.2 Retrieval

**Hybrid:** pgvector (HNSW, cosine) for semantic similarity + Postgres `tsvector`/GIN for keyword +
metadata filters (KC, source, learner scope). Results fused (e.g. reciprocal-rank fusion); optional
re-rank later. Retrieval is always **scoped** (by guru/KC/learner) and returns provenance for
grounded, citable generation.

> Measured 2026-09-08 (S76): because retrieval is always scoped, the vector arm is answered
> **exactly** — the join to `sources` keeps the planner on `ix_chunks_source_id` and the HNSW
> index is never reached. That is correct and, per pgvector's own guidance, appropriate for a
> selective filter; it costs about 4 µs per chunk the learner owns. `poe retrieval-recall`
> reports the plan, its recall against an exact baseline, and the `ef_search` trade if we ever
> want the index instead.

---

## 7. The Learning Engine

### 7.1 Data model (core tables)

```text
subjects(owner_learner_id NULL=curated,    # knowledge graph nodes; ownership lives on the
         stakes,                           #   how much proof "mastered" takes here (7.4a)
         slug, private_source_derived,     #   subject and the rest of the graph inherits it
         publication_id, withdrawn_at)
topics, kcs
kc_edges(prereq_kc_id, kc_id, weight)      # prerequisite DAG
content_blocks(kc_ids[], type, body, ...)  # reusable lessons/wikis/questions, KC-tagged, cached
items(kc_ids[], type, stem, key, rubric_id)# assessment items (MCQ/cloze/short/long/flashcard)
rubrics(kc_id, criteria)                   # per-KC grading rubrics
learners(is_admin, auth_subject, suspended_at, ...)  # the account row is Guru's; the credential
                                           #   is not. auth_subject = the provider's unique id
learner_sessions(learner_id, token_hash,   # Guru's own opaque sessions, checked every request
                 expires_at, revoked_at, impersonated_by_id)
invitations(email, invited_by_learner_id,  # enrollment is invite-controlled by this row, not
            provider_invitation_id,        #   by a provider dashboard toggle
            accepted_at, revoked_at)
curriculum_proposals(learner_id,           # server-side record that a draft came from uploads —
                     grounded_in_sources)  #   never routed through the client
publications(source_subject_id, published_subject_id, author_id, author_handle, status,
             snapshot jsonb, excluded_item_ids jsonb, reviewer_id, reviewer_handle,
             reviewed_at, review_note)     # the frozen copy an administrator reviewed (7.1a)
learner_kc_state(learner_id, kc_id, ability, uncertainty, last_seen, due_at,
                 achieved_at,              # kept once reached; never cleared by decay
                 transferred_from_kc_id,   # a head start from a linked component, provisional
                 transferred_at, transfer_confirmed_at)  #   until real answers confirm it
concept_links(kc_a_id, kc_b_id, scope,     # cross-subject pair: endorsed by an admin (curated)
              verdict, endorsed_by, reason) #   or the judge (private); never by name alone
concept_link_decisions(learner_id, link_id, decision)  # the learner's own accept/decline/revoke
learner_profiles(learner_id, created_at, updated_at)               # the "how they learn" model
profile_dimensions(learner_id, key, value jsonb, uncertainty,      # one row per dimension
                   kind, source, updated_at)  # kind=trait|state, source=behavioral|self_report
learning_events(...)                       # immutable, replayable, KC-tagged (see 7.5)
lesson_plans(learner_id, goal, steps[],    # adaptive teaching policy
             guidance, goal_closed_at)     #   guided|exploration; closure writes no evidence
conversations, messages
sources, chunks(embedding vector, tsv, provenance jsonb)
memory(learner_id, kind, content, embedding)
llm_calls(request_id, role, model, usage, cost, node)
```

### 7.1a Ownership and reviewed publication

Three constraints in the schema carry most of the privacy guarantee, and each exists because the
obvious alternative leaks:

- **Slugs are unique per owner, not globally.** `UniqueConstraint(owner_learner_id, slug)` for
  owned rows plus a partial unique index for curated ones (Postgres `NULL` is not equal to itself,
  so one constraint cannot cover both). A single global unique slug turned the de-duplication
  suffix into an existence oracle: creating "Calculus" and getting `calculus_2` told a stranger
  that somebody else already had a subject by that name.
- **`private_source_derived` is a latch.** Any ingestion path sets it; nothing clears it. A subject
  built from a learner's uploads can never be published, and the flag is read from a server-side
  `curriculum_proposals` row rather than travelling through the browser — a bit handed to the
  client is a bit the client can drop.
- **`publications.snapshot` is the reviewed artifact.** Approval materializes the stored JSON, not
  the live subject, so an author cannot edit into an approval. `publications ↔ subjects` is a
  deliberate FK cycle (`use_alter=True`), because the copy points back at what produced it.

Withdrawal and superseding both unlist without deleting: a learner already studying a withdrawn
subject keeps it. Retention splits the publication row — the author's handle is cleared on account
deletion, the reviewer's is retained, on the same reasoning as `impersonations`.

### 7.2 KnowledgeTracer interface (swappable)

```python
class KnowledgeTracer(Protocol):
    def estimate(self, learner_id, kc_id) -> Estimate:        # (ability, uncertainty)
    def update(self, obs: Observation) -> None:               # one graded interaction
    def due_reviews(self, learner_id) -> list[ReviewItem]:    # via FSRS
```

`Observation` carries `learner_id`, `kc_ids` (+weights for multi-KC items), `score ∈ [0,1]` (partial
credit), `item difficulty`, latency, hints. Implementations are swappable (Elo/Glicko now → DKT
later) and may be ensembled.

**Assistance discount.** Mastery is a claim about unaided ability, so an assisted attempt is a
noisier measurement of it, not a smaller success. Hints reported by the caller plus prior attempts
at the same item *in the same sitting* scale the observation's weight by `1 / (1 + scaffolds)`
(`app/learning/evidence.py`), which in a Glicko update reduces both the ability move and the
uncertainty shrinkage — symmetrically, in either direction. Guided practice hints and re-asks the
same problem, so without this three scaffolded rounds read as three independent demonstrations.
Repeat exposure is windowed: meeting the same item weeks later is the retention practice FSRS
schedules and counts fully.

**Evidence weights (W2).** Assistance is one of six factors `evidence.weigh` multiplies: production
vs recognition (with a guess floor on the score), assistance, delay since the last exposure,
transfer to a new setting, grader reliability per item type, and independence (a flat repeat
discount, plus `cap_factor`, a cap on one component's total weight per sitting). Each caller
names its `Rules`: `TRACER` for mastery and three for the question-format beliefs. Today only
assistance is active in the tracer, which keeps its output identical to before W2
(`tests/test_evidence_golden.py`); the others are uncalibrated and wait for real learner data.
Every evidence event records its tier — `measured`, `inferred` or `self_reported` — and an
observation records the factors behind its `credit` (event schema 6). Only `measured` evidence
may ever satisfy a mastery bar.

**Prerequisite propagation (W3).** A measured answer also informs the prerequisites of the
component it measured (`app/learning/propagation.py`). A pass gives each direct prerequisite a third
of its weight and the next level a ninth; a diamond's shared ancestor takes the larger path, not the
sum. A failure spreads a tenth across the direct prerequisites only, in proportion to each one's
variance, and a prerequisite the grader named takes 80% of that. This evidence is `inferred`: it
moves a separate *combined* estimate on `learner_kc_state` (`combined_ability`,
`combined_uncertainty`), never the measured `ability`/`uncertainty` mastery reads, so it cannot
make anything mastered. A component's total inferred weight is capped at the larger of one answer's
worth and its measured weight. Each prerequisite that moved gets a `prerequisite_inference` event
with the share, the weight before and after the cap, and the prior and posterior. The combined
estimate sets the difficulty of a component's first practice question, and a detour goes to the
prerequisite that would take most of the blame (the least certain) rather than the first in order.
All the shares are named, uncalibrated constants.

### 7.3 Continuous estimator (Elo/Glicko-style) — baseline

Per-KC continuous ability `θ` and per-item difficulty `d`; treat each interaction as a "match":

```text
expected = 1 / (1 + 10^((d - θ)/400))          # logistic expectation
θ        += K * (score - expected)             # score ∈ [0,1] supports partial credit
d        -= K_item * (score - expected)        # items drift; or calibrate via IRT offline
```

Use the **Glicko/TrueSkill** variant to carry an **uncertainty** (rating deviation) that shrinks with
evidence and grows with elapsed time — driving "assess more here vs. trust this." These formulas are
the **starting point** to validate empirically behind the interface, not a contract.

### 7.4 Hierarchical roll-up

KC ability aggregates upward to topic and subject as a **weighted mean** (weights from edge
importance/coverage), with uncertainty propagated (e.g. weighted variance); untested KCs widen a
node's uncertainty. **Multi-KC items** apportion the update across their tagged KCs by weight (an
additive approximation; PFA/AFM is the principled upgrade later). The dashboard reads every level so a
learner drills from "Calculus 62% (wide)" into "Integrals 40%, integration-by-parts weakest."

Since W3 a roll-up (`app/learning/rollup.py`) is a distribution, not a single mean: the estimate and
its spread, a count of components in each status (`untested`, `inferred`, `in_progress`,
`mastered`), and `coverage`, the fraction measured. `untested` and `in_progress` are distinct states
in the schema and the API, and `inferred` is neither: never answered, but suggested by answers
elsewhere. The estimate itself still rolls up measured evidence only.

### 7.4a What "mastered" claims

`mastery_policy(level)` in `app/learning/mastery_policy.py` is the only place a stakes level becomes
a rule:

| Level | Bar on `ability − 2·uncertainty` | Unaided correct answers also needed |
|---|---|---|
| `curiosity` | 0.25 | the delayed check: two, at least a day apart |
| `exam` (default) | 0.5 | the same |
| `safety` | 1.0 | three, on three different questions, over at least seven days |

The bars for `curiosity` and `safety`, and the safety counts, are uncalibrated.

- **Whose level.** The curriculum call reads one from the goal onto `subjects.stakes`. A learner can
  choose their own (`PUT /subjects/{id}/stakes`), except on a `safety` subject, which stays there.
- **Two questions, two answers.** `KCStanding.ready` (the bar alone) is what the planner moves on at.
  `KCStanding.status` is the claim, and needs the bar and the evidence, or an `achieved_at` already
  recorded. An achievement is kept through later misses and through a raised level.
- **What may set it.** Measured answers only. Placement answers and linked head starts move the
  combined estimate, which mastery does not read; self-ratings and inferred evidence move neither.
- **Testing out.** `POST /kcs/{id}/test-out` offers an unaided question one level harder, up to three,
  ending at the first miss. A miss corrects the estimate like any answer, but proposes no detour and
  removes no achievement.
- **Reasons.** `status_reason` writes one line for every component short of mastered, and the subject
  mastery read returns it.

### 7.4b Where to start, and what comes next (W7, V23)

- **The probe.** `app/learning/starting_point.py` is the search, pure over the goal's prerequisite
  graph; `app/services/starting_point.py` runs it inside the first lesson through
  `POST /conversations/{id}/starting-point`. The run is kept as `starting_probe` and `starting_point`
  events, which are decisions, not evidence. The conversation's phase is `finding_start` until the
  lesson's first turn ends.
- **Placed is not mastered.** A passed-over step is `skipped` with `passed_over` set to `placed` or
  `easy`. Both are read afresh on every revision, so undoing a placement or missing a later question
  reopens the step. Neither touches `achieved_at`.
- **Next component.** `lesson_plan.next_component` is pure and runs only when the component under way
  has closed, or when where to start has just been settled.

### 7.4c Skills shown by doing them (W8, V24)

- **What can show a component** is `kcs.evidence` and `kcs.criteria`. `app/learning/modality.py` holds
  each form's grader quality; a form missing from `QUALITY` has no grader. Raise a value only from
  measured agreement with labelled photos.
- **One gate.** `mastery.record_observation` turns an answer into a self-report when its form is not
  the component's, so no caller can record a description of a skill as evidence of it.
  `mastery_policy.certifiable` decides whether any amount of evidence may be called mastery.
- **The task** is an item of type `performance`, made from the component with no model call. Its
  answer is `{"photo_ids": [...]}` or, for the learner's own word, `{"rating": 1-4}`. Every way of
  picking a question routes through `session_runner.is_performed`; probes, test-outs and chat checks
  leave these components alone.
- **Marking.** `app/learning/photo_grading.py` calls the `VISION` role once per attempt. A result with
  `recorded` false wrote nothing and used up no round. `grading_snapshots` keeps the criteria and
  prompt; `poe regrade` and the evaluation areas skip photo grades, since neither reads pictures.
- **Photos** are `attempt_photos` rows (`app/services/attempt_photos.py`), not sources: never
  searched, quoted or shared. The row outlives the picture, so a deleted photo cannot count twice.

### 7.4d What the learner is told, and how they can begin (W9, V25)

- **State and reason.** `mastery.where_it_stands` returns each component's state, a one-line reason
  and whether it was measured. `turn_common.build_check_result` puts the state before and after on
  the stored grade, so a reload says the same thing; the map uses the same rule (`KCStanding.status` and `.reason`).
- **Reply length.** `app/services/reply_format.py` asks for 120 words and allows 150. A longer reply
  is logged as `reply.over_limit` and split by the client (`replyParts.ts`) without a model call.
  Lessons laid out in blocks are exempt. `tests/fixtures/reply_parts.json` holds both sides to one
  rule.
- **Equations.** Every prompt that writes learner-facing text includes `MATH_FORMAT`
  (`app/learning/math_text.py`), the one form the client reads. The same module's `loads` accepts
  the unescaped backslashes models leave in JSON.
- **Ways in.** `ChatTurnRequest.door` is `problem`, `explain`, `quiz` or `teach_back`. It applies to
  one turn, skips the goal gate, and adds a note to the instructions. `problem` and `explain` pose
  no question. `teach_back` creates a written item on the component under way, graded like any other.

### 7.4e The understanding web, and notes built from answers (W10, V26)

- **State.** `app/learning/understanding.py` turns `KCStatus` and the estimates into a state
  (`untested`, `weak`, `shaky`, `solid`), a basis (`measured` or `inferred`) and a band: the expected
  score two standard deviations either side of the estimate. An inferred reading is never `solid`.
  `mastery.lapsed` makes a mastered component `shaky` or `weak` when an answer after it was achieved
  went badly; time alone only sets `check_due`. `achieved_at` is not changed.
- **Endpoints.** `GET /subjects/{id}/understanding` returns nodes and prerequisite edges, with the
  prerequisites that live in other subjects the learner can see. `GET /kcs/{id}/understanding`
  explains one node from stored events only: its answers, their causes, the answers elsewhere that
  moved it, and what it builds on. Neither calls a model.
- **Note evidence.** `app/learning/note_evidence.py` writes the mistake and explanation atoms from
  graded events: the learner's words, the recorded cause and the attempt id. The model that distils
  a note cannot write, change or drop them. With no recorded cause the note says so.
- **Views.** `note_renders.selection` is `full` or `focus`. A render is made when its view is opened,
  and `focus` is made again when a state it depended on changes. `_keep_covered` puts back any atom
  a merge lost. A learner's own edits are shown whole in both.
- **Careless.** `FailureKind.CARELESS` is a slip on an idea the learner otherwise showed. The
  tutor points at it and teaches nothing; when it keeps happening, it suggests a way to check.

### 7.5 Event log = DKT's training set

Every interaction appends an immutable `learning_event`: `(learner_id, kc_ids, item_id, response,
score, latency, hints, model_meta, ts)`. This replayable, KC-tagged log is exactly what **DKT** needs
later; we earn it passively while Elo/Glicko runs. Swapping in DKT touches only a `KnowledgeTracer`
implementation.

### 7.6 Assessment & grading

Auto-gradable items (MCQ/cloze/fill-in-blank) grade deterministically. Open responses are graded by
an **LLM rubric** (SMART) against the item's per-KC rubric into a **graded score**; calibrated
placement/unit tests use full **IRT (2PL/GRM)**. All paths emit an `Observation`.

### 7.7 Lesson-plan policy

Given goal + learner model (mastery **and** profile, §7.8), generate objectives →
**prerequisite-ordered KCs** (topo-sort over the DAG, gated by mastery+uncertainty) → steps with
**tier-scaled scaffolding**. The plan is followed by the session runner and **revised on evidence**
(mastery gains, struggles, FSRS due reviews, profile shifts) — an adaptive policy, not a static
document.

### 7.8 Learner profile (the *how*)

A multi-dimensional, **behavior-derived** model of how a learner learns — sibling to the tracer,
behind its own swappable interface. Evidence-based dimensions only; modality preference is captured
as a UX/engagement signal, not a mastery lever (rationale: MASTERPLAN §4.8).

```python
class LearnerProfile(Protocol):
    def get(self, learner_id, dim: DimensionKey) -> DimensionValue:   # value + uncertainty
    def update(self, learner_id, signals: Sequence[Signal]) -> None:  # from events/telemetry
    def snapshot(self, learner_id) -> dict[DimensionKey, DimensionValue]  # for policy + dashboard
```

- **Dimensions** (one `profile_dimensions` row each), across four families: *cognitive & pace* (pace,
  optimal-challenge band, error-type, load tolerance), *metacognition* (calibration, help-seeking,
  persistence), *motivation & affect* (goal orientation, engagement/flow, confidence), *context &
  preferences* (interests, representation engagement, reading level/accessibility, session logistics).
- **Each value** has `uncertainty`, a `kind` — **trait** (slow-moving; updated via EWMA) vs **state**
  (dynamic; recent-window/session-scoped) — and a `source` (behavioral vs self-report).
- **Estimation is behavior-first.** Per-dimension estimators consume the same `learning_events` log +
  session telemetry: pace from rolling latency/throughput; error-type via a `FAST`-model classifier
  over wrong answers; calibration by comparing self-prediction prompts to outcomes; affect via
  heuristics (error streaks, pace collapse) + optional `FAST` signal. **Cold-start:** a short optional
  intake + signals from the refinement gate + placement seed values at high uncertainty; behavioral
  evidence dominates as it accrues.
- **Consumption.** The lesson-plan policy and content-assembly graph read a `snapshot`: pace/challenge
  → step size + desirable-difficulty item targeting; error-type → remediation/feedback style;
  help-seeking/persistence → hint policy + intervention timing; interests → example/analogy selection;
  reading level → language complexity; representation engagement → format/UX (always offer
  multi-representation).
- **Learner-facing & privacy.** Surfaced on the dashboard ("how you learn"); the learner can view and
  **reset** dimensions. Sensitive data — in scope for the privacy gate (MASTERPLAN §8).
- **Beliefs, not counts (W4).** Every dimension's uncertainty comes from a posterior over its
  evidence, never from how many answers there were (`app/learning/posterior.py`): a Beta for rates
  (persistence, engagement, goal orientation, each interest's share of messages, steering), a
  Normal-Gamma for unbounded quantities (log answer time early and late, target difficulty, drift,
  hints per answer, writing grade, log session length), a Dirichlet for categories (error type,
  note format, start hour). Consistent evidence settles a belief faster than scattered evidence of
  the same size. `value` stays what was observed; the posterior is stored in
  `profile_dimensions.belief`. Evidence halves every 60 days and is discounted again for each
  subject started since, so a stale belief looks stale. All of it uncalibrated.
- **Confidence band.** At uncertainty ≤ `CONFIDENT_UNCERTAINTY` (0.35) a belief is "fairly sure",
  otherwise "still working out"; the profile API returns the band and each belief behind it. The
  planner draws each parameter from its belief once it is fairly sure and uses the plain default
  before, so exploration fades as confidence rises. The format is always a Thompson draw (W1).
- **Tolerances and claims.** A setting (`app/learning/preferences.py`) is a tolerance and always
  wins. What a learner says *works* for them is a stated claim (`app/learning/claims.py`): picked
  from a list, set on a scale, ranked, or written in their own words (mapped to claims by `FAST`;
  only the claims are kept). Each is a `stated_claim` event that seeds its belief at
  `STATED_PRIOR_STRENGTH` (two outcomes' worth), so outcomes overturn it. When the format drawn
  goes against a stated one because the learner's own evidence favours it, the step carries
  `approach_note`.
- **Steering and the probe offer.** `steering` is how much the learner wants Guru to lead: seeded by
  a stated claim and the guidance setting, moved by what they did with offers (an exploration
  detour taken or skipped, a probe accepted or declined). After a failed answer Guru offers to check
  the likeliest prerequisite (the grader's named one, else the one W3 would blame most); the offer
  rides on the grade and `POST /probe-offers/{id}` takes or declines it. It runs by itself only
  under the `auto_probe` setting, which Guru never sets: once steering is fairly sure and at least
  `GURU_LEADS_MEAN` (`app/services/steering.py`), an offer suggests the switch, once. A settled
  lean either way also tells the tutor who takes the lead, except while a question is on the
  table. A first lesson's choice (try first, or see an example) is stored as a stated claim here,
  not as a setting (W9).

---

## 8. API, Auth, Observability

- **API:** versioned `/api/v1`; Pydantic schemas distinct from ORM; SSE for streaming + HITL events;
  consistent error envelope; cursor pagination. OpenAPI schema drives the typed frontend client.
- **Auth (hosted identity, owned authorization):** `app/core/identity.py` is the only module that
  imports the Clerk SDK, behind an `IdentityProvider` protocol with a fake for tests. The browser
  proves who it is to Clerk and spends that token once at `POST /auth/exchange`; from there the
  request carries Guru's own opaque session token, and `get_current_learner` resolves it exactly as
  before — `learner_id` was threaded everywhere from day one, so this was a dependency swap rather
  than a refactor. Guru keeps invitations, the `is_admin` tier, suspension and audited visits.
- **Authorization:** ownership, not roles. `is_visible_to` / `is_writable_by` in
  `app/services/knowledge.py` gate every graph id; a subject is one learner's own or curated, and
  `learners.is_admin` is the single global tier. Sharing goes through reviewed publication
  (§7.1a), never a visibility flag on the original.
- **Observability:** structured logs + request IDs; LLM/tool tracing; per-call token+cost
  (`llm_calls`); an **eval harness** for educational correctness + grading reliability treated as a
  release gate (wrong teaching is worse than none).

---

## 9. Background Work & Deployment

- **Jobs:** FastAPI `BackgroundTasks` early; a real queue (**taskiq** or **arq** + **Redis**) from
  Phase 4 for ingestion, content pre-generation, memory write-back, analytics. Jobs are idempotent
  and resumable.
- **Dev:** `docker compose` brings up Postgres+pgvector, Redis, and (optionally) Ollama. `FAST` runs
  locally; `SMART`/`GENIUS` hit OpenRouter with a dev key.
- **Prod:** OpenRouter as the first inference integration (broad, swappable); a hyperscaler
  (Bedrock/Vertex/Azure) added later for data-residency/compliance. Stateless API behind the queue +
  workers; the role registry makes prod model choices configuration.

---

## 10. Testing

- **Unit:** pure logic + services against `FakeProvider` — fast, offline, deterministic (CI default).
- **Tracer:** property tests (mastery rises with correct answers, uncertainty shrinks with evidence,
  roll-up monotonicity).
- **Integration:** real Postgres (transactional rollback per test); **Ollama** for realistic local
  generation without token cost.
- **Eval:** golden/eval sets for grading reliability and content correctness; DSPy optimizes against
  these and they gate prompt changes.

---

## 11. Dependency Introduction Timing

Heavy frameworks earn their place; introduce them at the phase that needs them, behind thin seams:

| Dependency | Enters at | Why then |
| ---------- | --------- | -------- |
| Ollama / OpenRouter + role registry | Phase 2 | first real model calls |
| Redis + taskiq/arq | Phase 4 | ingestion/pre-generation need async jobs |
| LangGraph | Phase 5 | first branching/HITL/multi-step workflows |
| FSRS lib | Phase 3 | retention scheduling in the loop |
| DSPy | Phase 8 (data-dependent) | needs eval datasets from the event log |
| Vision-LLM OCR / Whisper | Phase 4b | heavier ingestion modalities |
