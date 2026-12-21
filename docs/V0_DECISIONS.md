# Guru v0 — accepted decisions and remaining delivery work

Recorded: 2026-09-16. Source: the maintainer's numbered responses in the **Review Guru product
progress** task. This record supersedes conflicting earlier proposals in the masterplan, roadmap,
and suggestions tracker. It records agreed behavior, not a claim that the behavior has shipped.

## Release objective

Complete the remaining product and engineering work toward independent use by invited adults,
following sustained founder testing. Subjects remain unrestricted. Keep the current modular
application, provider-role abstraction, continuous estimator, and separate FSRS retention model.
Evaluation starts with estimator calibration and grading agreement. Business strategy is outside
this development effort.

## Accepted product decisions

| Decision | Accepted behavior | Related work |
| --- | --- | --- |
| V01 — Release | Independent invited-adult use, with founder testing first. No public-registration launch is implied. | S08, S21, S58–S60 |
| V02 — Goal status | Achievement is a threshold-based assessment with time-sensitive confidence. Sustained evidence substantially above the threshold can establish stronger understanding. Learners may explicitly mark a goal done. Use `ability - 2 * current_uncertainty`; calibrate the sustained-evidence duration from data. | O03, S01, S12, S14, S18, S46, S59 |
| V03 — Ownership | Learner-generated curricula, graphs, questions, and teaching material are private by default. Sharing requires an explicit reviewed publication path; private-source-derived material stays private. | S25, S29, S33 |
| V04 — Transfer | Link genuinely equivalent concepts across subjects, preserve the context of the original evidence, and use a short confirmation when the new application demands it. Names alone do not establish equivalence or merge estimates. | S24, S22 |
| V05 — Sources | General knowledge may supplement learner-selected sources with clear attribution. Offer a sources-only mode. Unassigned material is not silently added to an unrelated conversation. | S26–S28, S55 |
| V06 — Web scope | All URL ingestion and external web access are disabled for v0, including learner-supplied links. Crawling/discovery may return in v1/v2. File uploads and existing stored material remain available. Amended by V22: one background job may search the web for a component's sources. | S30–S31, Phase 6 |
| V07 — Guidance | Exploration proposes substantial prerequisite detours; guided mode may take them automatically. Both allow skipping. Side discussions pause practice, with explicit resume/skip behavior and preserved attempt state. | S09, S11, S15, S16, S52 |
| V08 — Flashcards | Think, reveal, then self-rate. Self-rated flashcards update retention scheduling; independently graded answers supply ability evidence. Preserve the distinction in events, analytics, and replay. | S10, S13, S14, S54, S56 |
| V09 — Preferences | Explicit learner settings win. Provide global defaults and subject overrides. Adapt within the selected guidance level; inferred preferences remain inspectable and resettable. | S16, S43–S44 |
| V10 — Notes | Preserve the exact wording of learner edits. Automatic additions belong in editable surrounding sections; conflicting rewrites are suggestions. Retain revision history. | S38–S41 |
| V11 — Removal | Distinguish archiving from deletion. Offer an explicit action to also forget derived learning from a source or conversation, backed by provenance and evidence recomputation. Ordinary deletion explains separately retained artifacts. | S42, S61 |
| V12 — Retention | Learning artifacts remain until explicitly deleted. Initial configurable diagnostic/backup retention is 30 days. Account deletion disables access immediately, with a seven-day recovery window and an explicit erase-now path. Apply expiry selectively: preserve durable learning history, learner edits, and required deletion-suppression records. | S17, S29, S61 |
| V13 — Alpha admin | Give authenticated administrators broad sudo privileges for alpha: inspect and act across learner accounts. Do not require the learner-enabled support access proposed earlier. Keep the actual actor, effective learner, actions, and reason visible in an audit trail. Fine-grained roles can follow alpha. | S21, Phase 10 |
| V14 — Evaluation | Start with synthetic/public fixtures and explicitly selected examples from founder use. Keep private evaluation copies traceable. Founder review is the initial human-review route; particular private examples have not yet been selected. | S18, S27, S59, S76–S77 |
| V15 — Inference | Choose a stable initial provider/model configuration, enforce configurable spending caps, and report costs by feature. Provider/model names and actual monetary limits are not selected by accepting this approach. | S37, S47–S50, Phase 9 |
| V16 — Operations | Prefer a single-region deployment, same-site app/API, and managed data services where practical. Initial recovery objectives: at most 24 hours of data loss and four hours to restore, subject to a demonstrated drill. These are targets, not achieved guarantees. | S21, S60 |
| V17 — Format beliefs (2026-12-21) | Question formats carry Beta beliefs, and the planner draws a format from each one's `retained` belief: how often the learner beats the tracer's expectation when answering unaided a day or more after practising in that format. Immediate answers only seed it. This steers which format is offered and nothing else: mastery logic, `achieved_at`, `retention_shown_at` and `KCEvidence` are untouched, and `KCEvidence` stays the one definition of retention. | GURU_SPEC W1 |
| V18 — Evidence weights (2026-12-21) | One function, `app/learning/evidence.py` `weigh`, decides how much an attempt counts, as a product of six factors: production vs recognition (with a guess floor), assistance, delay, transfer, grader reliability and independence (including a per-sitting cap per component). Each caller names its rule set; at the shipped defaults the tracer discounts only hints and repeats, and the format beliefs keep W1's numbers, so no output changed. The worked-example discount and the sitting cap exist but are off until tuned on real learner data. Every evidence event records a tier (`measured`, `inferred`, `self_reported`), and only `measured` evidence may ever satisfy a mastery bar. | GURU_SPEC W2 |
| V19 — Prerequisite propagation (2026-12-21) | Evidence on a component flows to its prerequisites as `inferred` evidence (`app/learning/propagation.py`): a pass at a third of its weight up to two levels, a failure at a tenth to direct prerequisites, split by uncertainty, with most of it on a prerequisite the grader named. Inferred evidence moves a separate combined estimate, never the measured one, so it can never satisfy a mastery bar, and a component's inferred weight is capped at the larger of one answer's worth and its measured weight. Roll-ups report coverage and a count per status, and `untested`, `inferred`, `in_progress` and `mastered` are distinct states in the API. The probe offer ("this may be down to X, want to check it?") and its auto-run switch wait for W4's steering belief and the dashboard redesign; guided mode still inserts detours automatically. |
| V20 — Profile beliefs and stated claims (2026-12-21) | Every profile dimension's uncertainty comes from a posterior over its evidence (Beta, Normal-Gamma or Dirichlet), aged by time and by new subjects, never from a count. The planner acts on a belief only once it is "fairly sure" (uncertainty ≤ 0.35) and draws from it, so exploration fades as confidence rises. Settings are tolerances and always win; what a learner says works for them (a choice, a scale, a ranking or free text) is a stated claim worth two outcomes, which outcomes overturn. `score_by_format` is removed. A steering belief, moved by offers taken or declined, lets Guru suggest the `auto_probe` switch; only the learner sets it. | W4 asked for beliefs with confidences and stated priors. A count-based uncertainty cannot tell consistent evidence from scattered evidence, and a stated claim treated as a setting can never be corrected by what actually works. Tolerances stay hard so nothing the learner ruled out is ever tried on them. |
| V21 — Mastery claims (2026-12-21) | A subject has a stakes level (`curiosity`, `exam`, `safety`), read from the goal by the curriculum call and changeable per learner, except that `safety` is a floor. `mastery_policy` in `app/learning/mastery_policy.py` is the one place a level becomes a rule: a bar on the conservative estimate (0.25, 0.5, 1.0) and the unaided evidence needed besides (two answers a day apart; for safety, three different questions over seven days). `exam` is the default and is V02's rule unchanged. "Mastered" now needs the bar and that evidence, or an achievement already recorded, which is kept even when the stakes rise; the planner still moves on at the bar alone. Placement answers and linked head starts set only the combined estimate, never the measured one mastery reads. A learner can ask to be tested on any component: up to three unaided questions, ending at the first miss, which corrects the estimate and triggers no detour or probe offer and removes no achievement. Every component short of mastered carries a one-line reason. The curiosity and safety numbers are uncalibrated. | GURU_SPEC W5 |
| V22 — Goal-first curriculum (2026-12-21) | A subject needs only a goal. A broad goal gets a coarse map: two model calls whatever its size, the outline and the starting branch. The other branches stay visible as not mapped yet and are mapped when the learner asks, or shortly before the plan needs them. Uploads are an offer on the finished map; picking files teaches it only from them and keeps the map. This amends V06 for one background job: it searches the web, through OpenRouter's paid search, for pages that support a branch's components, and sends the subject, topic and component names and nothing else. Learner link imports and the tutor's own web access stay off. How far to search is a setting with a subject override: reference works, trusted sources (default), or the wider web; every page keeps the tier of its site. A component is sourced (two separate reliable sites, or the learner's own material), partly sourced, or model knowledge only; the wider web alone never makes it more than partly sourced. In subjects created from here on, an answer on a model-knowledge-only component counts for half and cannot support a mastery claim, though the planner still moves on; if search is off or finds nothing, that can last, and the learner is told why. Subjects created earlier keep their rule. The half weight and the two-site rule are uncalibrated. | GURU_SPEC W6 |
| V23 — Starting level (2026-12-21) | A learner's first lesson in a new subject opens with at most five written questions that find where to start. Each asks about the prerequisite that best splits what is still undecided, beginning midway between what the learner said they know and the goal: a pass presumes everything beneath it known, a miss presumes everything built on it unknown, and three misses with no pass stop it. "I don't know this yet" steers the search and is not evidence. The answers are ordinary measured evidence; the components passed over are `placed`, which is not a claim of mastery, and the learner can undo it. The goal's own components are never passed over. The next component is one whose prerequisites are all ready or passed over, preferring one not probably known already, then one with prerequisites; a component under way is not switched. Three unaided passes in a row on different questions move the plan on and offer a test-out, and a later miss brings the component back. After a right answer, guided practice poses the next question without a worked example. The placement form's hidden light test is removed. The five, the three misses and the three passes are uncalibrated. | GURU_SPEC W7. It asked for a high conservative estimate on each prerequisite, which one answer cannot give (about -1.4 against a bar of 0.5), so nothing would have been ready after a probe; "ready or passed over" replaces it, and a wrong placement is caught by the existing detours. Reaching the bar takes about fourteen right answers, so an easy component needed another way forward. |
| V24 — Practical skills, photos first (2026-12-21) | A component says what can show it: `written`, `photo`, `audio`, `video` or `timed`, with a few criteria an observer could check. The curriculum call sets both. Only an answer in that form is evidence of ability. Anything else about a skill, a graded written answer included, is recorded as self-reported and changes no mastery. A photo is judged one criterion at a time as met, not met or unclear; one unclear criterion means the photo is not marked and the learner is asked for a better one. A marked photo is ordinary measured evidence at half weight, because its grader's agreement with people has not been measured. That half is not halved again for a component with no source: the grader factor is the weakest of its doubts, not their product. A photo counts once. Guru has no grader for the other three forms, so those components are taught, labelled "can't check this yet", and passed over on the learner's word without being called mastered. A component at `safety` stakes cannot be called mastered until the grader for its form reaches 0.8 (`SAFETY_MIN_QUALITY`); until then Guru says what it cannot see and suggests a coach. Photos are re-encoded on arrival, which removes location and camera details, and kept until the learner deletes them. | GURU_SPEC W8, phase 1. A false claim of mastery is worse than a missed one, most of all where a mistake injures someone. Half weight makes "mastered" slow: about 22 perfect photos at the curiosity level and 26 at the exam level. That is accepted, because three good unaided photos in a row already move the plan on. Guru cannot tell who took a photo, or whether a second attempt really was somewhere new. |
| V25 — Flows (2026-12-21) | After an answer the learner sees the idea's new state and a one-line reason; numbers are one tap away. "Not checked yet", "just a guess" and "needs work" never look alike. A tutor reply runs to 150 words of plain prose at most; a longer one shows its first part and "Keep going", with no second model call. A learner can begin from a problem, from "explain this", from "quiz me", or by teaching an idea back. Teaching back is evidence, graded like any written answer; "explain this" is not. Choosing to try first or to see an example in a first lesson is a guess about the learner that later behaviour can overturn, not a setting; how the idea was pitched, and hints, are still offered as settings. Guru explains each thing once, where it first appears, and there is no tour. The 150 words is uncalibrated. | GURU_SPEC W9. The flows are where mastery is decided, so a learner has to be able to see what Guru believes and why. Whether they can within five minutes is judged by a person with [WALKTHROUGH.md](WALKTHROUGH.md), not by a test. |
| V26 — Notes and the understanding web (2026-12-22) | The server decides what each idea is: untested, weak, shaky or solid, whether that was measured or inferred, and how wide the estimate still is. A guess is never solid. A mastered idea stops showing as solid only when a later answer goes badly; time alone marks a check as due, and the record of mastery is kept either way. The web on Progress draws every idea and what it builds on, and replaces the topic rings; each idea opens to the stored answers behind its state, and no model writes that explanation. A note carries the learner's mistakes and explanations in their own words, copied by code from the graded answers with the recorded cause, or a statement that no cause was recorded. A note has two views: "Focus" shortens what is solid and shows what is slipping, and opens first; "Everything" drops nothing. A learner's own edits are never shortened. "Careless" joins the causes a grader can record. The line between weak and shaky (an even chance on an average question), the width of the band, and how many mistakes and explanations "Focus" keeps are uncalibrated. | GURU_SPEC W10. A learner has to be able to see what Guru believes, what it only guesses, and what that rests on. A note a model could reword would not be evidence of what the learner did. |

An alpha admin is a role of an authenticated account, not a bypass of authentication. Sudo must
preserve who actually performed a mutation; it must not make an administrator's activity look like
an independent learner attempt. Broad product access does not require exposing passwords, session
tokens, or provider secrets.

## Follow-up decisions and deferred operating choices

- **Goal confidence:** use `ability - 2 * uncertainty_at(now) >= goal_threshold`. This is a
  conservative bound on the individual estimate, not a population percentile or a calibrated
  confidence percentage. Independent evidence must span time; calibrate that duration from data.
  Exact thresholds and freshness requirements remain measurement-dependent. Explicit learner
  closure never changes measured ability.
- **Web intake:** disable every URL-import and external web-access path in v0, including explicit
  learner links, retries, queued jobs, and the tutor's web tool. Preserve existing stored material.
- **Operating configuration:** propose paid-evaluation budgets, alpha caps, hosting/domain/mail,
  and provider choices later, once the product is built. Continue local implementation and offline
  testing now. Paid runs and deployment remain deferred. Private evaluation examples must be
  explicitly identified before use.

## Goal-model interpretation to resolve in the focused design

The current implementation checks ability >= 1.0 and uncertainty <= 0.5
(`app/services/lesson_plan.py::mastered_kc_ids`). These are documented provisional constants.
`GlickoEstimator.decay` increases uncertainty, capped at its configured maximum, while leaving
ability unchanged. FSRS independently schedules retention reviews.

Consequently, increasing uncertainty alone cannot guarantee that an arbitrarily high past ability
estimate will eventually fall below a threshold. The new design must consider evidence freshness
and retention as well as the conservative estimate. It must distinguish:

- the learner choosing to finish or archive a goal;
- current evidence meeting its target;
- a historical achievement established across independent checks over time;
- current evidence becoming stale and requiring reassessment.

Closing a goal does not fabricate assessment evidence. A historical achievement does not promise
permanent knowledge. Merely waiting above a threshold, without new independent demonstrations,
does not earn the sustained-evidence state. The final API names and transition rules belong in the
focused goal-policy implementation; the conservative estimate is now accepted.

## Delivery sequence

Each row is a workstream requiring focused, independently verifiable slices. No row is implemented
merely because the decision is accepted. Preserve existing learner work through migrations; do not
reset the current database to simplify ownership or evidence changes.

| Order | Workstream | Concrete completion evidence |
| --- | --- | --- |
| 1 | Identity, private ownership, and alpha administration | Invite-controlled access; authenticated admin role and audited sudo; private curriculum/item/content boundaries; reviewed publication; existing-data ownership migration; real mail seam and account recovery; cross-learner tests through the actual API. |
| 2 | Learning evidence and goal policy | Flashcard reveal/rating separated from ability; server-recorded evidence kind; reproducible event replay; rubric/item/prompt versions; goal status with temporal confidence and independent checks; graph integrity under concurrency; confirmed cross-subject links; adjustable detours and pause/resume. |
| 3 | Source and teaching quality | Explicit source scope and sources-only behavior across all generation paths; honest insufficient/conflicting-source responses; structure-preserving extraction; usable citations and historical references; safe retained URL intake if selected; versioned reindexing; duplicate-source recovery. |
| 4 | Durable learner work and controls | Exact note-edit preservation; preferences and inferred-profile controls; correctable memories and provenance; incremental refresh; archive/delete/forget/export flows; account-deletion recovery and erase-now; background cleanup that respects live references and suppression records. |
| 5 | Reliability and resource limits | Restart-safe checkpoints and migration lifecycle; real Redis delivery and worker-race tests; short resumable ingestion stages; strict resource/spend limits; cancellation and partial-call accounting; provider-error UX; prompt/model/version attribution; measured history/query budgets. |
| 6 | Evaluation and release gates | End-to-end browser journey; failure injection; migrations against existing data; deterministic CI and contract gates; expanded datasets, DSPy modules, and ablations; live calibration and human/model grading comparisons once the data and budget exist. Preserve the distinction between software correctness, model quality, and educational effectiveness. |
| 7 | Operated invited alpha | Configured production inference and email; deployment and secret delivery; alert polling/delivery/history; database and object-store backups; measured restore/rollback drills; sustained founder testing followed by observed and independent invited use. |

Full publication and concept transfer depend on the private-ownership boundary. Erasure and replay
depend on provenance and event semantics. Goal-policy changes depend on separating self-reports
from demonstrated ability. Live evaluation depends on suitable data and approved budgets, not just
the existence of report commands. Deployment depends on the actual operating configuration.

Some existing tracker sections contain an original gap followed by a later repair. Inspect the
current call path and the latest evidence before scheduling a repair a second time. Keep the
original numbered findings as historical evidence and append fresh implementation results.

## Verification and completion rules

- Use deterministic providers for ordinary tests. Paid inference is an explicit evaluation run.
- Exercise changed service/API call paths, including ownership, retries, concurrency, and existing
  data; testing a helper alone does not establish its callers use it.
- Run the relevant backend/frontend checks and API contract/migration gates when their boundaries
  change. Add real-browser and queue/process tests for behavior those layers alone can establish.
- Record what was tested, what the result proves, and what remains unmeasured. Do not promote
  “implemented” to “educationally validated” on the basis of passing software tests.
- Synthetic calibration cannot supply real learner thresholds or relevance judgments. Keep those
  evidence-dependent tasks open until suitable observations exist.

## Already deferred

All URL ingestion and external web access, DKT, institutional/LMS work, billing, younger learner tiers,
native mobile/desktop clients, and offline operation remain outside this v0 effort. Uploaded-file
adapters and current desktop-web features remain in scope.
