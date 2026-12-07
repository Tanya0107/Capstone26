# Requirements Traceability Matrix (skeleton to book)

Scope note (D8, D9): the book frames requirements around math but the official
scope is all subjects. Subject is a parameter everywhere. Metric targets are
verified via stratified subject sampling: math, science and history, one per
subject type, reported per subject and overall.

| Req | Description (short) | Where implemented |
|---|---|---|
| FR1 | Teacher goals input | frontend app/teacher/create + GoalsForm (controlled by the page so a 504 returns the filled form, NFR7) + GET /api/generation/subjects driving the subject and grade selects from the served corpus; GenerationRequest |
| FR2 | Auto curriculum generation | agents/orchestrator + agents/pipeline/* + agents/standards (MOE corpus, D4) |
| FR3 | Agentic self-correction | agents/pipeline/critic_agent + answer_compare (normalization guard) + hint_audit (review time leak check over hints and scaffold steps, D27) + orchestrator loop + config.SUBJECT_TYPES (D8) + evaluation/critic_stress_test.py with critic_stress/ seeds and plants (Step 5.4, D26, DEV evidence in results/dev_runs/critic_stress_baseline.json and critic_stress_baseline_plus_leak_check.json) |
| FR4 | Automated quality scoring | app/evaluation/scoring (inline ROUGE-L with the Hebrew tokenizer, plus the post response BERTScore task that patches the module doc) + routes/generation + /evaluation (offline BLEU and reported metrics, Step 5.3) (D17) |
| FR5 | Review Dashboard | app/teacher/dashboard lists the teacher's own modules through lib/firebase/modules.listenToMyModules, which is how a module is reached at all (D20, Q13), then app/teacher/review/[moduleId] + ReviewEditor + CriticMetricsPanel. The module is reassembled on the client from curriculumModules, exercises and exerciseSolutions by lib/firebase/review.fetchModuleForReview, whose written shape is pinned by StoredCurriculumModule and StoredExercise and guarded by tests/test_firestore_repo.py |
| FR6 | Semantic distance to memory bank | core/memory_bank (ingest, retrieve, cold start seed) + routes/feedback + Firestore find_nearest with the vector index in firestore.indexes.json (D3). The Review Dashboard files one record per edited field through lib/api/feedback.postTeacherEdits, not one per save, because a whole module blob would score below EDIT_SIGNIFICANCE_THRESHOLD and be discarded |
| FR7 | Publish to distribution list | PublishModal + lib/firebase/review.publishModule. One batched write creates the assignment and denormalizes assignedStudentKeys onto the module and every exercise doc, which is what the security rules read (D11) |
| FR8 | Telemetry aggregation + dashboards | core/telemetry computes ATT, TCV and HSR from the raw heartbeats (D25: ATT is the median spell of work, split at the idle cutoff and at a change of exercise; TCV is active time over completed units, not wall clock; HSR is help requests over problems that have a beat), GET /api/analytics/assignment/{key} aggregates them per student for one assignment, and AnalyticsDashboard renders them with a row per student on the roster. A student with no telemetry is reported as unknown rather than zero, and ngs is null until the pilot supplies pre and post tests (R1). Verified against hand computed values in evaluation/results/dev_runs/analytics_dashboard.json |
| FR9 | Browse/select/launch programs | app/student/dashboard joining three listeners, lib/firebase/firestore.listenToAssignments, listenToAssignedModules and listenToMyProgress, so a publish from the teacher's browser renders a complete card with no reload and no fetch per row (D21). Needs the assignments(assignedTo contains, status, publishedAt desc) index |
| FR10 | Workspace + scaffolding | app/student/workspace/[assignmentId] + ExerciseCard + ScaffoldingSteps, which discloses one step per request rather than the whole breakdown. Exercises come from lib/firebase/firestore.listenToModuleExercises, which needs the exercises(assignedStudentKeys contains, moduleKey, order) index. The Fig 4 state machine is one number, currentExerciseOrder, written by upsertProgress to a derived document id (D21) |
| FR11 | Socratic bot, no answers | agents/tutoring/socratic_agent + answer_leak guard + question_generator ladder + SocraticBot + adversarial leak tests + exerciseSolutions split (D11, firestore.rules + rules.test.ts). Step 4.6 wires the sidebar: SSE tokens revealed progressively, a typing indicator carrying the whole inference (NFR8), and every send counted as a help request. The guard is re-verified through the UI with a canary in the solution and no authored hints, so every hint in the acceptance run was model generated: evaluation/results/dev_runs/socratic_bot_demo.json shows the canary absent from the DOM, from every response body read, from the raw SSE wire and from the stored transcript |
| FR12 | Affective state detection | tutoring/adaptive_strategy (documented heuristics over ATT/HSR/idle) + lib/firebase/telemetry, which now supplies those inputs: a 15s heartbeat that beats only while the tab is visible and something was typed or pointed at since the last beat, so idle time never accrues rather than being subtracted later (Step 4.5, D22) |
| FR13 | Feedback + progress history | The Socratic transcript is mirrored into tutorTurns and read back when an exercise opens, so a conversation survives a reload (D15, D23). Plus ProgressSummary, used twice: the completion message and submitted count in the workspace, and the per assignment history on the student dashboard (the View History use case). It shows no learning gain, by design, because a gain needs the pilot pre and post tests (R1). compute_ngs computes that gain in Phase 5, Step 5.6 |
| NFR1 | UI < 2s | Next.js SSR/CSR split; design tokens and self hosted fonts in tailwind.config.ts plus styles/globals.css (no third party font request, no swap shift); Lighthouse proxy on the shells (Step 4.1), full check in Phase 5 |
| NFR2a | Tutor turn <= 15s | tutoring/socratic_agent deadline + settings.tutor_turn_timeout_seconds (D13) |
| NFR2b | Generation <= 900s | orchestrator budget + latency field + routes/generation 504 mapping + scripts/dev_latency_runs (DEV p50/p95 evidence) (D13) |
| NFR3 | 500ms sync | Firestore onSnapshot listeners everywhere, including every read on the student surface (lib/firebase/firestore), nothing polls. Verified live teacher to student in evaluation/results/dev_runs/student_workspace_demo.json |
| NFR4 | RBAC | firestore.rules + rules.test.ts + api/deps + ProtectedRoute |
| NFR5 | Telemetry anonymization | lib/firebase/telemetry writes a telemetryEvents document field by field from the TelemetryEvent contract and nothing else, so no name, email or answer text can reach the log even by accident. Measured in evaluation/results/dev_runs/telemetry_session.json: every event in a 251s session carried exactly the seven contract fields, and the log was searched for the student's email, display name and the exercise prompt with no hit. Teachers read the log, the owning student cannot read it back, and nobody updates or deletes it (firebase/rules.test.ts) |
| NFR6 | 99.5% uptime | /health + load-test monitoring (Phase 5). The deployed check uses /health, because Cloud Run reserves /healthz |
| NFR7 | Graceful degradation | lib/student/answerBuffer buffers the answer draft on every change and keeps a durable queue of unacknowledged submissions, because the Firestore SDK retry queue lives in memory and a reload while offline loses it (D21). Plus the Goals screen 504 handling. lib/firebase/telemetry keeps its own durable queue for the same reason, and a beat written with the connection cut waits in localStorage and lands on reconnect, verified in evaluation/results/dev_runs/telemetry_session.json |
| D5, R10 | Hebrew RTL UI | app/layout.tsx (lang he, dir rtl, Heebo and Assistant via next/font) + AppShell role themes + logical property audit (Step 4.1) |
| NFR8 | Loading indicators | LoadingIndicator staged over the six orchestrator stages, estimates taken from the measured DEV medians, with a regeneration hold state (D18) + SSE streaming |


## Use Case to FR to Implementation (Fig 1, revised model per D10)

| Actor | Use Case | FRs | Entry point |
|---|---|---|---|
| Teacher | Create Enrichment Program | FR1, FR2, FR3, FR4 | app/teacher/create, POST /api/generation |
| Teacher | Review Content (extend: Modify Content) | FR5, FR6 | app/teacher/review/[moduleId], POST /api/feedback/edits |
| Teacher | Publish Program to Distribution List | FR7 | PublishModal, assignments collection |
| Teacher | Monitor Student Analytics | FR8 | app/teacher/analytics, GET /api/analytics |
| Teacher | View Performance Evaluation | FR8, FR13 | app/teacher/analytics |
| Student | Browse and Select Enrichment Program | FR9 | app/student/dashboard |
| Student | Solve Enrichment Problems (include: Browse and Select) | FR10, FR13 | app/student/workspace/[assignmentId] |
| Student | Interact with Teachable Agent (extend of Solve) | FR11, FR12 | SocraticBot, POST /api/tutor/turn and /turn/stream, transcript mirrored to tutorTurns (D23) |
| Student | View History | FR13 | ProgressSummary on app/student/dashboard |

Internal automation intentionally absent from Fig 1 but present as FRs:
generation pipeline (FR2), agentic self correction (FR3), algorithmic scoring
(FR4), memory bank learning (FR6), scaffolding (FR10), affective state
detection (FR12).

Terminology note: Fig 1 says Teachable Agent. Architecture docs and code use
Socratic Tutoring Agent and Pedagogical Bot. Same component.

End to end coverage (Step 5.1): one automated test,
`backend/tests/test_e2e_teacher_to_student.py`, walks the whole chain in a
single run against the Firestore emulator with the models faked. It covers
Create Enrichment Program through to Solve Enrichment Problems: a teacher's
goals produce a persisted module (FR1, FR2, FR4), the answer is split away
from the student readable exercise (R6), a publish makes the unit reachable
by one student (FR9), the tutor answers a demand for the answer without
giving it and the turn is mirrored (FR11, FR13), a help request is logged
(the HSR numerator, FR8 inputs), and progress reaches completion (FR10,
FR13). What it deliberately does not cover is authorisation, because the
Admin SDK bypasses security rules: that proof is `firebase/rules.test.ts`.
See D24 for both boundaries.
