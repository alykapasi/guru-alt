"""Typed application settings, loaded from the environment (prefix ``GURU_``).

All configuration flows through :class:`Settings`. Code never reads ``os.environ``
directly (except the beartype-claw guard in ``app.__init__``, which must run before
this module can be imported).
"""

from enum import StrEnum
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DecisionMode = Literal["off", "shadow", "live"]
"""How a Jev decision is used (S81/S83): not asked, asked and only recorded, or allowed to decide."""


class AppEnv(StrEnum):
    """Deployment environment. Drives logging style and runtime type-checking."""

    DEV = "dev"
    TEST = "test"
    PROD = "prod"


class Settings(BaseSettings):
    """Application settings. Override any field with ``GURU_<FIELD>`` env vars."""

    model_config = SettingsConfigDict(
        env_prefix="GURU_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: AppEnv = AppEnv.DEV
    debug: bool = False

    # PostgreSQL (async driver). Host port 5433 — see docker-compose.yml.
    database_url: str = "postgresql+asyncpg://guru:guru@localhost:5433/guru"
    db_echo: bool = False
    # Per process (the API and each worker build their own engine). A streamed tutor turn holds
    # two connections — its turn lock and its request session — so the library default of
    # 5 + 10 capped the API near seven concurrent turns. Keep the total across processes under
    # Postgres's max_connections.
    db_pool_size: int = 10
    db_max_overflow: int = 10

    # Redis — declared now, used from Phase 4 (background jobs).
    redis_url: str = "redis://localhost:6379/0"

    # Object storage (S3-compatible) — raw uploaded files. Dev defaults target the
    # MinIO docker-compose service; prod overrides via GURU_BLOB_* env vars.
    blob_endpoint_url: str = "http://localhost:9000"
    blob_bucket: str = "guru-uploads"
    blob_access_key: str = "minioadmin"
    blob_secret_key: str = "minioadmin"
    blob_region: str = "us-east-1"

    # Ingestion: cap uploads (streamed to disk, so this bounds disk not RAM) and choose where
    # the pipeline spools blobs. Default cap 1 GiB; None tmp dir = the system default.
    max_upload_bytes: int = 1_073_741_824
    ingest_tmp_dir: str | None = None

    # Ingestion job control (S37). ``max_upload_bytes`` bounds the bytes that arrive; it bounds
    # nothing about what they *expand into* — a 40 MB PDF can be tens of millions of characters
    # and thousands of embed calls. These cap the work itself, per job.
    #
    # A claim's lease is derived as ``ingest_job_timeout_seconds + ingest_lease_grace_seconds``
    # rather than configured separately, so the lease *strictly dominates* the job's own
    # deadline: a job still running cannot have an expired lease, and an expired lease
    # therefore means the worker died. That removes any need to renew a lease mid-job —
    # renewal would have to commit, and the only transaction available to commit is the one
    # holding the job's half-written chunks. The grace covers the gap between the timeout
    # firing and the FAILED status landing.
    #
    # ``ingest_max_attempts`` stops a source that kills its worker every time from cycling
    # forever. ``ingest_max_concurrent_jobs`` is an exact cap, taken as advisory-lock slots — see
    # app/services/ingest_slots.py.
    ingest_job_timeout_seconds: int = 3600
    # The checkpointer's own pool (S17). Small on purpose: it is used only when a graph pauses
    # or resumes, which is a fraction of requests, and it is a second pool against the same
    # database as the application's own.
    checkpointer_pool_min_size: int = 1
    checkpointer_pool_max_size: int = 4
    checkpointer_connect_timeout_seconds: float = 10.0
    # A process that could not reach the database at startup retries, doubling the wait.
    checkpointer_retry_seconds: float = 5.0
    checkpointer_retry_max_seconds: float = 60.0
    ingest_lease_grace_seconds: int = 120
    ingest_max_attempts: int = 3
    ingest_max_concurrent_jobs: int = 4
    # How many of the concurrent ingestion jobs one learner may hold at once (S37), so one
    # learner's pile of uploads cannot take every slot. Uncalibrated (S18).
    ingest_max_jobs_per_learner: int = Field(default=2, gt=0, le=16)
    ingest_max_extracted_chars: int = 20_000_000
    ingest_max_chunks: int = 5_000

    # Reconciliation (S36). A source row is committed before its job is enqueued, so a queue
    # outage between the two leaves a source nobody will ever process. The sweep re-enqueues
    # anything stranded that long — PENDING with nothing happening to it, or PROCESSING with a
    # lapsed lease — and parks what has exhausted its attempts as FAILED, so an abandoned
    # source is visible rather than sitting in PENDING where nothing would look at it again.
    # The grace must exceed normal queue latency, or the sweep re-enqueues jobs merely waiting
    # their turn. Interval 0 disables the worker's background sweep.
    ingest_reconcile_grace_seconds: int = 300
    ingest_reconcile_interval_seconds: int = 120
    ingest_reconcile_batch: int = 100

    # Ingestion concurrency/batching (Phase A large-doc speed). Scanned-PDF pages are OCR'd
    # with at most ``ocr_concurrency`` vision calls in flight; chunk embeddings are sent in
    # batches of ``embed_batch_size`` with at most ``embed_concurrency`` batches in flight.
    # DB writes stay serialized regardless — only the network/CPU work is parallel.
    ocr_concurrency: int = 5
    embed_batch_size: int = 128
    embed_concurrency: int = 4

    # Audio/video ASR (Phase 4b). Transcription runs on faster-whisper (optional dep — install
    # the ``asr`` extra); these pick the model size + runtime. Defaults are CPU-friendly.
    asr_model: str = "base"
    asr_device: str = "cpu"
    asr_compute_type: str = "int8"

    # Video demux (Phase 4b). The ffmpeg/ffprobe binaries (system tools, not a Python dep) split
    # a video into its audio track (→ ASR) and up to ``video_max_keyframes`` evenly-spaced frames
    # (→ vision-OCR). Point the *_bin settings at non-default paths if not on PATH.
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"
    video_max_keyframes: int = 20

    # Per-chunk KC auto-tagging (Phase 4b). After chunking, the FAST model tags each chunk with the
    # KCs it teaches, scoped to the source's subject/topic. Tags below the confidence floor are
    # dropped; at most ``kc_tag_concurrency`` tagging calls run at once (DB writes stay serialized).
    kc_tag_min_confidence: float = 0.5
    kc_tag_concurrency: int = 5

    # Logging
    log_level: str = "INFO"
    log_json: bool = False  # False = human-friendly console; set True in prod.

    # CORS (Phase 7): origins allowed to call the API from a browser. Dev default is the Vite
    # dev server; prod overrides via GURU_CORS_ORIGINS (JSON array, e.g. '["https://app.example"]').
    cors_origins: list[str] = ["http://localhost:5173"]

    # Auth (S21). The session cookie is the browser's credential; the same token is also
    # accepted as a bearer header, for tests, curl, and anything that is not a browser.
    session_cookie_name: str = "guru_session"
    session_ttl_hours: int = 24 * 14
    # Kept for a week after revocation so "your session ended" stays distinguishable from a
    # token that never existed; after that the row is purged (``auth.purge_expired``).
    session_revoked_retention_hours: int = 24 * 7
    # Off by default because the dev server is plain HTTP and a Secure cookie would simply
    # never be sent. Production must set it, and ``app.core.release`` refuses to start without.
    session_cookie_secure: bool = False
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    # None = host-only, which is right unless the API and the app are on sibling subdomains.
    session_cookie_domain: str | None = None

    # Hosted identity (S21). Clerk proves who a person is; Guru still decides what they may do.
    # No secret key means no provider: /auth/exchange and the invitation routes answer 503, and
    # /auth/dev-login is the only way in — which production refuses to start with.
    clerk_secret_key: str | None = None
    # The instance's public key (Clerk dashboard → API keys → JWKS public key), PEM-encoded.
    # With it, verifying a session token touches no network.
    clerk_jwt_key: str | None = None
    # Which origins' tokens are accepted, checked against the token's `azp`. Empty means the
    # origins CORS already trusts.
    clerk_authorized_parties: list[str] = []
    # Where an invitation link lands: the frontend's sign-up route.
    clerk_sign_up_url: str | None = None

    # Scoped impersonation (P10) — the alpha support affordance, and the seam that makes
    # removing it later a deployment change rather than an argument. Off by default: a
    # capability for acting as another person should be something a deployment turned on.
    # With it off the endpoints answer 404 rather than 403, because a capability that is not
    # enabled should not announce itself.
    impersonation_enabled: bool = False
    # The credential is what is time-boxed, not the administrator's own session. Short enough
    # that forgetting to end a visit is not a standing grant onto somebody's account, long
    # enough to read a lesson plan and a source list without racing a clock.
    impersonation_ttl_minutes: int = 15

    # The operational endpoints' second credential (P10). They are read by an administrator
    # through the portal *and* by a monitor, and the monitor is the reason this exists rather
    # than an admin session being the only way in: resolving a session is a database read, so
    # an instance whose database is sick cannot authenticate the very administrator who needs
    # to ask it what is wrong. A static token answers without touching a row. Sent as
    # ``X-Ops-Token``; unset means the endpoints admit administrators only, and
    # ``app.core.release`` refuses to start production that way.
    ops_token: str | None = None

    # Spend watch (S60). Cost has been recorded per call since Phase 1 and capped per learner
    # since S47; nothing looked at the total, so the failure mode was a bill discovered monthly.
    # None = report spend but assert nothing about it.
    spend_window_hours: int = 24
    spend_budget_usd: float | None = None
    # Recorded on every model call (S48) so a change in cost or quality can be tied to a
    # release. Set by the deployment; "dev" otherwise.
    app_version: str = "dev"
    # How stale the deployment's spend total may be when the guard reads it (S47): summing the
    # whole window on every call would cost more than the calls it protects.
    spend_guard_cache_seconds: int = 30

    # Alert thresholds (S60). These are the numbers docs/OPERATIONS.md tells an operator to
    # watch, in the one place something can evaluate them.
    alert_pending_age_seconds: float = 900.0
    alert_expired_leases: int = 1

    # How often the worker deletes sessions that can no longer authenticate anybody. An auth
    # table nobody prunes grows for the life of the deployment; 0 turns the sweep off.
    # How long a conversation may sit untouched before its paused graph state is discarded
    # (S17). Durability was only half a lifecycle: nothing ever ended a checkpoint, so the
    # table only grew and a practice abandoned in March stayed resumable in September. Weeks
    # rather than days because the cost of being wrong is asymmetric — a pruned checkpoint
    # costs a learner their place in one paused exercise, and a kept one costs a row.
    checkpoint_retention_days: int = 30
    # V12. How long a deleted account can still be restored by signing in, and how long
    # diagnostic rows (model-call accounting, finished turns, alert history) keep anything that
    # points at a learner. 0 disables a sweep's interval, as elsewhere.
    account_recovery_days: int = 7
    diagnostic_retention_days: int = 30
    account_erase_interval_seconds: int = 300
    erasure_retry_interval_seconds: int = 300
    diagnostic_expiry_interval_seconds: int = 3600
    alert_stuck_erasure_attempts: int = 10
    # 0 disables the sweep, like every other interval here.
    checkpoint_purge_interval_seconds: int = 6 * 3600

    session_purge_interval_seconds: int = 3600

    # How often the worker evaluates the alert conditions and records what changed (P11).
    # A minute is frequent enough that an incident is noticed within one, and — because only
    # *transitions* are written — costs nothing in rows when nothing is happening. 0 disables
    # the loop, the same switch every other sweep here uses.
    alert_poll_interval_seconds: int = 60

    # The development sign-in seam: a single endpoint that issues a session for the dev learner
    # with no credential, so `poe dev` and the frontend work without anybody registering first.
    # It is the one piece of the old stub that survives, it is visible in the OpenAPI schema
    # rather than hidden in the resolver, and production refuses to start with it on.
    dev_auto_login: bool = True

    # LLM — code references *roles*; each role maps to "provider:model" per env.
    # Providers: ollama (local), openrouter (cloud), anthropic. Dev defaults to
    # Ollama so chat works offline; prod overrides via GURU_MODEL_* env vars.
    model_fast: str = "ollama:llama3.2"
    model_smart: str = "ollama:llama3.2"
    model_genius: str = "ollama:llama3.2"
    # VISION must resolve to a *multimodal* model (image input). Dev: an Ollama vision
    # model (pull `llama3.2-vision`); prod maps to a multimodal Claude.
    model_vision: str = "ollama:llama3.2-vision"
    model_embed: str = "ollama:nomic-embed-text"

    # Web search for a component's sources (W6, V22): "openrouter:<model>", or empty for off. It
    # is paid per search and sends topic and component names out, so nothing turns it on by
    # default. Only the background sourcing job uses it.
    model_search: str = ""

    # Embedding vector dimension — must match the EMBED model's output (nomic = 768) and
    # the pgvector column. Changing the EMBED model's dim is a schema migration.
    embed_dim: int = 768

    # Transport limits applied to every provider SDK client. The 60s ceiling is per network
    # read, not per turn, so a long streamed answer is unaffected — it bounds a provider that
    # has stopped responding. Retries are the SDK's own (connection errors and 429/5xx only).
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 2
    # How long a learner is asked to wait when a provider rate-limits a call and names no wait
    # of its own (S49). Uncalibrated, listed in the S18 inventory.
    provider_retry_after_seconds: float = Field(default=20.0, gt=0)

    # Whole-request bounds (S47). A streamed turn ends at turn_deadline_seconds keeping its
    # text; any other request answers 504 if it has not started responding by
    # request_deadline_seconds. Uncalibrated guesses, listed in the S18 inventory.
    turn_deadline_seconds: float = Field(default=120.0, gt=0)
    request_deadline_seconds: float = Field(default=180.0, gt=0)

    ollama_base_url: str = "http://localhost:11434/v1"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_api_key: str = ""
    anthropic_api_key: str = ""

    # Jev, TypeSafe's System One decision model (S78). It answers typed questions about a turn;
    # it never writes text. Each question has its own mode — `off` (never asked), `shadow` (asked
    # and recorded beside today's model call, which still decides) or `live` (a confident answer
    # decides and the model call is skipped). Everything is off by default, so CI, the browser
    # journeys and a fresh checkout need no key. See docs/RUNBOOK.md §14.
    typesafe_api_key: SecretStr = SecretStr("")
    decision_model: str = "jev-1.13.0"
    decision_intent_mode: DecisionMode = "off"
    decision_fully_correct_mode: DecisionMode = "off"
    # Choice confidence (intent) and P(yes) (fully_correct) at or above which a live answer is
    # used. Tuned from `uv run poe decision-report`, per question, never from vendor claims.
    decision_intent_threshold: float = Field(default=0.9, ge=0.0, le=1.0)
    decision_fully_correct_threshold: float = Field(default=0.9, ge=0.0, le=1.0)
    # A live question waits this long for Jev, then today's path runs.
    decision_live_deadline_ms: int = Field(default=800, gt=0)
    # A shadow request's own timeout. Nobody waits on it; it only bounds a stuck request.
    decision_shadow_timeout_s: float = Field(default=5.0, gt=0)

    # Default cap on assistant output tokens for a chat turn.
    chat_max_tokens: int = 2048

    # Largest message a learner may send. Rejected by the schema, before anything is paid for.
    # Generous enough to paste a long question or a code sample; short of "paste a book".
    chat_max_input_chars: int = 20_000

    # How many prior messages a turn carries into the prompt. Every turn used to forward the
    # *entire* conversation, so a long-running conversation's cost and context grew without
    # bound until the provider refused it. Durable facts survive truncation through
    # app/memory/, which is the product's existing answer to long-conversation continuity.
    chat_history_max_messages: int = 40
    # How much transcript one read of a conversation returns (S62). Distinct from
    # chat_history_max_messages, which bounds what a *turn* forwards to a model: this bounds
    # what the client renders, and the two answer to different costs.
    chat_transcript_page_size: int = 100
    chat_transcript_page_max: int = 500
    # The conversation list a client renders (S62): a page, like the transcript.
    chat_conversation_page_size: int = 50
    chat_conversation_page_max: int = 200
    # The source library a client renders (S62). Larger than the conversation page: the
    # picker shows many at once.
    sources_page_size: int = 100
    sources_page_max: int = 500

    # Rolling 24h per-learner ceilings, checked before a turn starts. Both are enforced
    # because neither covers the other: cost is unknown for a model with no price entry (see
    # app/llm/pricing.py), and tokens say nothing about how expensive a model is. Either
    # exceeded refuses the turn. 0 disables that ceiling.
    learner_daily_cost_usd_limit: float = 5.0
    learner_daily_token_limit: int = 2_000_000

    # Max negotiation rounds for the refinement gate before it auto-commits the latest proposal.
    refinement_max_rounds: int = 3

    # Gap (minutes) beyond which two consecutive learning events are treated as different
    # sessions — shared by every profile estimator that reasons about session-scoped behavior,
    # and by the tracer's repeat-exposure discount (mastery.recent_attempts_at_item): one
    # notion of "the same sitting", not two that can drift apart.
    profile_session_gap_minutes: int = 30

    # How long after first meeting a component an unaided demonstration has to be before it
    # counts as *retained* rather than just answered (S14). One day is a deliberate floor,
    # not a calibrated value: it separates "later that week" from "immediately after being
    # shown", which is the distinction the estimate cannot currently make at all. What the
    # right interval is — and whether it should vary by component — needs the delayed-outcome
    # study S59 covers.
    retention_min_days: float = 1.0

    # How long after a component's latest unaided answer a retention check is arranged if
    # FSRS has not surfaced it first (S14). Read as at least `retention_min_days`: a check
    # sooner than that could not count. v1-arbitrary like its neighbours; S59 calibrates.
    retention_probe_days: float = 7.0

    # The lower confidence bound a component must clear to count as mastered. v1-arbitrary,
    # the same standing as the two thresholds it replaces and as retention_min_days above:
    # not calibrated against outcome data. Compared against ability - 2 * uncertainty
    # (tracer.CONSERVATIVE_K, per V0_DECISIONS V02), so ability 1.0 needs uncertainty 0.25 —
    # about twelve straight correct answers on a medium item from a cold start. A setting rather than a module
    # constant in services/lesson_plan.py because mastery.record_observation needs it too,
    # and app/learning/ importing from app/services/ is the wrong direction.
    mastery_conservative_bar: float = 0.5

    # When ability evidence stops counting as current. Uncalibrated, like the two settings
    # above it: the estimate cannot express this at all — decay caps uncertainty and never
    # lowers ability, so an arbitrarily high past score never lapses on its own — which
    # leaves a flat window as the honest stand-in until S59's delayed-outcome study supplies
    # a real one. Generous on purpose: staleness is reported and never acted on, so erring
    # long costs little.
    goal_evidence_max_age_days: float = 60.0

    # How often practice should aim for the learner to succeed. Practice and assessment want
    # opposite things from a question (see app.learning.difficulty): this is the teaching side,
    # and it is a taste parameter, not a derivation — 0.75 is the middle of the range the
    # desirable-difficulty literature keeps landing in, chosen here because failing most of
    # what you are given does not teach. Uncalibrated against our own learners (S18).
    practice_target_success_rate: float = 0.75

    # A prerequisite detour (S11) sends a stuck learner one level upstream before returning
    # them to the component they were on. Two triggers: the grader naming a prerequisite
    # outright, which acts immediately, and this behavioural fallback for everything that
    # produces no diagnosis — most generated items are MCQs, which cannot produce one. Both
    # numbers are uncalibrated v1 choices in the spirit of the placement mappings: two failures
    # is "not a bad day", and half marks is "did not substantially do it" (S18).
    detour_failure_threshold: float = 0.5
    detour_min_failures: int = 2

    # How many times one prerequisite may be tried for one blocked component before the
    # planner stops offering it (S11). Nothing bounded this: the rule fires on the *current*
    # run of failures, so a learner stuck on a component whose prerequisite is not actually
    # the problem was sent back to the same prerequisite after every failed attempt, forever.
    # Two trips is enough to have tested the hypothesis; a third is the planner insisting.
    # Uncalibrated, like its neighbours (S18).
    detour_max_repeats: int = 2

    # How many passes in a row it takes to conclude a detour's prerequisite was never the gap
    # (S11). One correct answer is too small a sample to call a learner solid — a guess or an
    # easy item gets there — so a detour ends early only on this many consecutive unassisted,
    # untaught passes on different questions since it opened; a failure starts the count over.
    # Every one of those answers still feeds mastery as usual. Uncalibrated (S18).
    detour_disprove_passes: int = 3

    # Unaided passes in a row, on different questions, before the plan moves on from a component
    # that is plainly easy and offers a test-out instead (W7). Reaching the mastery bar on
    # practice aimed at 75% takes about fourteen, or twenty-six with no source behind it.
    jump_forward_passes: int = 3

    # A head start carried over an accepted concept link (S24) starts from the source's current
    # estimate, but never more certain than this: the idea was shown elsewhere, in another
    # context, and that is weaker evidence than showing it here. Uncalibrated (S18).
    transfer_uncertainty_floor: float = 0.6

    # How many passes in a row confirm a head start (S24): unassisted, untaught, on different
    # questions since the link was accepted, counted back from the latest attempt. Two rather
    # than detour disproval's three: this confirms an estimate already resting on measured
    # evidence elsewhere, where disproval starts from nothing. Until then the component is
    # provisional and never counts as mastered. Uncalibrated (S18).
    transfer_confirm_passes: int = 2

    # When a due review stops being worth self-rating (S09/S10). A flashcard is graded by the
    # learner's own rating, so a component failed repeatedly on review produces a falling
    # ability and no account of *why* — the one situation where the cheap format is the wrong
    # one. At this many consecutive failures the review is served as an open question instead,
    # which the grader can diagnose and split by component. Uncalibrated in the same spirit as
    # the detour triggers (S18); it deliberately shares detour_failure_threshold's definition
    # of "failed", because two thresholds that can disagree about that would let the same
    # attempt be a failure to one part of the system and not to another.
    review_diagnose_min_failures: int = 2

    # Cap on how many KCs a generated lesson plan targets at once — cost/UX bound on a
    # runaway subject graph. Review steps (due retention) are added on top, uncapped.
    lesson_plan_max_steps: int = 20

    # How many of the (soonest-due-first) due reviews GET /reviews/due eagerly resolves an
    # answerable item for — bounds worst-case LLM calls per request; the due list itself is
    # bounded separately (see due_reviews_limit), only item resolution beyond this is skipped.
    reviews_due_item_limit: int = 10

    # Hard cap on the due-reviews query itself (mastery.due_reviews) — deliberately much larger
    # than reviews_due_item_limit; a real (not "unbounded") bound so a learner with a huge
    # backlog can't pull unbounded rows in one request.
    due_reviews_limit: int = 200

    # Memory write-back (Phase 5). How many of a conversation's most recent messages get fed to
    # extraction — cost/UX bound. A candidate memory is
    # skipped as a near-duplicate if its cosine distance to an existing same-(learner, kind)
    # memory is at or below this threshold. How many memories a tutor turn retrieves for context.
    memory_extraction_window: int = 20
    # Refresh scheduling (S43). The worker looks for conversations and learners that have gone
    # quiet with unprocessed evidence every `refresh_poll_interval_seconds` (0 disables it),
    # claims at most `refresh_batch_size` of each per pass, and retries a failed item after
    # `refresh_retry_minutes`. `refresh_stuck_hours` is when a due item raises an alert. The
    # profile reads only the most recent events/messages. All uncalibrated.
    refresh_poll_interval_seconds: int = 300
    memory_quiet_minutes: int = 20
    refresh_retry_minutes: int = 60
    refresh_batch_size: int = 50
    refresh_stuck_hours: int = 6
    profile_event_window: int = 2000
    profile_message_window: int = 500
    memory_dedup_max_distance: float = 0.05
    # Beyond the duplicate radius, how close an existing memory must be to be judged as
    # possibly the same fact or one this replaces (S42). Uncalibrated.
    memory_related_max_distance: float = 0.25
    # Relevance floor for memory retrieval (S42). Without one, `limit` guarantees the nearest
    # memories come back whether or not any of them are about the question — a learner with
    # five memories had all five injected into every turn regardless of topic.
    #
    # 1.0 in cosine distance is orthogonality, so this excludes only memories that are
    # *unrelated or contrary* to the query, not merely weak matches. That is deliberately
    # conservative: a tighter floor is a relevance judgement, and the only instrument available
    # here is hash-derived test vectors, which cannot make one (the same reason S76 declined to
    # reshape retrieval). Tighten it against a real corpus, not against this default.
    memory_retrieval_max_distance: float = 1.0
    memory_retrieval_limit: int = 5

    # Max tool-execution rounds per agentic turn (Phase 6) — bounds worst-case LLM calls
    # (agentic_max_iterations + 1) per turn against a runaway tool-calling loop.
    agentic_max_iterations: int = 4

    # Live-fetch tool (Phase 6): cap on how much extracted webpage text fetch_webpage returns
    # to the model — cost/UX bound.
    fetch_webpage_max_chars: int = 6_000

    # Max attempt-rounds per guided-practice workflow turn (Phase 6) — same
    # cap-then-degrade-gracefully idiom as refinement_max_rounds / agentic_max_iterations.
    workflow_max_rounds: int = 3

    # Retrieval grounding for chat/workflow turns (Phase 7): smaller than retrieve()'s general
    # default since this runs on every subject-scoped turn and system-prompt length matters
    # more here than in a one-off tool call.
    chat_grounding_limit: int = 5

    # Notes (Phase 8). Caps on what one catch-up distillation reads — cost/UX bounds, same
    # idiom as memory_extraction_window. Messages come from subject-scoped conversations
    # past the note's watermark; outcome events from the topic's KCs.
    note_distill_max_messages: int = 150
    note_distill_max_outcome_events: int = 50

    @property
    def runtime_typecheck(self) -> bool:
        """Whether beartype runtime checks should be active (dev/test only)."""
        return self.env in (AppEnv.DEV, AppEnv.TEST)


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings singleton."""
    return Settings()
