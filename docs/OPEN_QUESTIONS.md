# Open Questions

Resolved questions moved to docs/DECISIONS.md (Q1 to Q4 are now D1 to D6,
Q10 to Q12 are now D12 to D14, Q6 and Q7 are now D15 and D16).

Q5 (blocks pilot) - Account provisioning. How are the pilot teacher and the
10 or more student accounts created? Seed script proposal in Phase 2, Step 2.5
is the dev default.

Q8 (blocks Phase 5, Step 5.3) - Gold standard authorship. Who writes and
validates the 5 reference units in Hebrew, and in what timeframe? Critical
path for the BERTScore, ROUGE and BLEU targets.

Q9 (Phase 5) - Deployment target. Local demo only, or deployed (for example
Vercel plus Cloud Run)? Affects the NFR6 uptime measurement methodology.

Q14 (found in Step 4.4, blocks nothing in Phase 4, affects FR8 and the
pilot) - Answer text has no server side home. The book Fig 4 schema has no
collection for what a student writes, and BUILD_GUIDE Step 4.4 asks for
localStorage buffering, so the workspace keeps the draft on the student's own
device and a submission is recorded as the progress advance alone (D21).
Three consequences worth a decision rather than a silence. A teacher can see
that a student submitted an exercise but not what they wrote, so there is no
grading and no reading of student work anywhere in the product. The Phase 5
CAR and behavioural figures are unaffected, since they are computed from
telemetry, progress and the pre and post tests, but anything the pilot wants
to say about answer quality would have no data behind it. And a student who
moves to another device loses their drafts, which is acceptable for a
classroom pilot and would not be for a real deployment. Resolving this means
either accepting it for Phase B and saying so in the book, or adding a
studentAnswers collection with its own rules, which is a change to the frozen
Phase 2 contract and needs to be asked for, not assumed.

Q15 (found while reviewing open items after Step 4.4, blocks nothing in
code, affects FR2 and Phase 5 Step 5.5) - Standards corpus validation. All
three snapshots under backend/app/agents/standards/il_moe carry
draft_pending_validation true at version 0.2.0-draft: math with 11 entries,
science with 9, history with 8. BUILD_GUIDE Step 3.3 names this as a pre-task
and says outright that the agent drafts the entries and the team validates
them against the source documents before merge. The drafting happened, the
validation did not. So the question is who checks those 28 entries against
the MOE curriculum documents, which editions, and by when. The work is
smaller than it sounds, because every entry already carries its Hebrew
standard text and a citation to a document and a chapter, so this is
verification rather than authorship.

Four consequences. First, the Intake Agent may only reference IDs that exist
in the grade slice it is given, so every unit's standards mapping inherits
whatever the snapshot says, and a mis-stated standard or an invented chapter
citation propagates into every unit generated for that grade and domain.
Nothing downstream catches it: the Critic verifies answers and claims, not
curriculum text. Second, Step 5.5 asks 3 subject-competent teachers per
subject to rate Standards Alignment. A rater who knows the curriculum will
mark a unit down for a standard the corpus stated wrongly, which scores the
snapshot instead of the generator and confounds that rubric dimension across
the whole panel. Validating the files first is far cheaper than explaining
the confound in the book afterwards. Third, this is not the same flag as
D17's reference_validated, which covers the gold reference units and belongs
to Q8. Both corpora are drafts today and both say so: a teacher picking a
draft subject on the Goals screen sees the notice carried by
SubjectOption.draftCorpus, so nothing is hidden and nothing in Phase 4 is
blocked. Fourth, a GenerationRequest whose subject has no corpus file is
rejected with 422 before the pipeline runs, so a pilot that wants a fourth
subject needs curation before it needs code.

Resolving this means either validating the three files and clearing the flag,
or deciding to run the pilot and Step 5.5 on a declared draft corpus and
saying so in the book, next to the alignment numbers rather than in a
footnote.

Q16 (found in Step 4.6, blocks nothing, affects FR11 presentation and the
demo) - The tutor writes Markdown and emoji, and the chat renders text
literally. A real hint from the acceptance run contained `**` around a phrase
and a trailing emoji, so a child sees the asterisks as characters on screen.
There are two places to fix it and they are not equivalent. Changing the
tutor prompt in `agents/tutoring` to forbid formatting is the clean fix,
since the hint is spoken text and nothing downstream wants markup, but it is
Phase 3 code and R2 keeps Step 4.6 out of it. Rendering Markdown in
`SocraticBot` instead would mean parsing model output into HTML inside a
child facing component, which buys a formatting feature and a sanitisation
problem at the same time. Stripping the markers in the client is a third
option and is the one that hides a prompt defect behind a cosmetic patch.
Recommendation is the prompt, folded into the next Phase 3 touch or Step 5.1,
and a note in the demo script until then so nobody is surprised live.

Q17 (found in Step 5.1, affects every future CI run) - The backend's
dependencies are not pinned and CI's Python is not the development Python.
`backend/requirements.txt` uses `>=` for all 20 or so direct dependencies, so
every CI run resolves whatever is newest that day and a green run proves
nothing about tomorrow's. This is not theoretical: this step found and fixed
a deprecation warning from `google-cloud-firestore` about positional `where`
arguments, which is exactly the kind of thing that becomes an error in a
minor release and breaks CI with no commit to blame. CI also runs Python 3.12
while the local venv is 3.13.9, so the two can disagree about wheels and
about behaviour.

Fixing it properly means pinning, and pinning is why this is a question
rather than a change. The exact versions on hand were frozen from a 3.13
interpreter, so writing them into a file that CI installs under 3.12 could
break the very thing Step 5.1 exists to deliver, and nobody can verify that
without running CI and iterating. The options are to pin from a 3.12
resolution produced in CI and commit the result, to align CI onto 3.13 first
and then pin, or to accept the drift for the pilot and say so. A pinned
`requirements.lock` taken from the current working set is kept outside the
repository at
`/Users/tanyanoritsin/Developer/Capstone26/emulator-backups/pip-freeze-pre-move.txt`
so the current working versions are at least recoverable.

Q18 (found in Step 5.4, blocks nothing, affects FR3 and the defense) -
The critic finds wrong answers and little else. PARTLY RESOLVED, see
docs/DECISIONS.md D27.

The DEV stress run caught 47 of 48 planted wrong answers but 0 of 9 invalid
steps, 0 of 6 ambiguous prompts under the strict definition, 1 of 6 false
claims as factual_error and 2 of 6 invented claims as unsupported_claim.
The wrong answer result rests on the deterministic guard and the D14
confirmation, and whatever rests on the pass 2 audit alone barely registers.

Done (D27). A deterministic leak check now runs over every hint and
scaffold step at review time. Replayed on the baseline run it adds 2 of the
9 step cases, the two that leak the answer, with no false positive, and it
found that two of the DEV seed units already leak their answer in a
scaffold step, which students would have seen unscreened.

Tried and reverted (D27). A gpt-4o audit pass judging every step, hint and
prompt one at a time reached 9 of 9 on steps but raised 16 false positives
(precision 0.36), rejected 7 of 12 clean controls, still found 0 of 6
ambiguous prompts, and made each critic run about 4 times slower.

Still open, two parts.
(a) Invalid steps that do not leak the answer, 7 of the 9 planted, and
ambiguous prompts. A model judge did not work at gpt-4o. The remaining
options are a judge that must quote a concrete wrong equation which is then
checked by sympy, a stronger critic model (a change to D1), or reporting
the limit in the book as it stands. A stronger model was measured (D28): gpt-6.2-sol
found 9 of 9 steps and 6 of 6 ambiguous prompts, but with so many false
flags that it rejected nearly every clean unit, so it is tied to Q19.
(b) The false versus unsupported labelling, where three of six false
claims came back as unsupported. A sharper verdict rule in the claim pass
was written and reverted unmeasured, because the OpenAI account ran out of
credits after 1 of its 12 cases. Re-trying it alone costs about $0.60 with
`--only factual_error,unsupported_claim,control --seeds
dev_history_ancient_g6,dev_science_ecosystems_g5`.

Q19 (found in the D28 model change, blocks the critic from 2027-01-14) -
OpenAI shuts gpt-4o down on 2027-01-14, and the critic has no measured
successor. gpt-6.2-sol finds nearly every planted flaw but rejects 11 or 12
of 12 clean units at both efforts tried, and takes 37s to 52s per review at
the median (D28). Options, cheapest first. (a) Calibrate the critic prompt
for it: judge at the unit's grade level, raise a hard flag only for a flaw
that would mislead a student, and leave pedantic gaps to soft types. About
$4 per stress run, probably more than one run. (b) Keep the hard decision
on the deterministic parts, the answer guard and the leak check, and let a
gpt-6.2 critic raise soft flags only. Cheap to build and to measure by
rescoring, but it gives up the recall gain on steps and claims. (c) Try
gpt-6.2-astra, about $19 a run and likely slower. (d) Another non-Anthropic
vendor, which keeps D1's independence but needs a new client path. Needs a
decision on which to try, each run is paid.
Measured offline for (b), at no cost: every model then approves 8 of 12
controls (the 4 rejections are the seeds' own leaks) and blocks 45 of 45
numeric wrong answers, but no false claim, worded wrong answer or
non-leaking invalid step is ever blocked, and gpt-6.2-sol leaves about 11
warnings on every clean unit (prompt_log, Q19 option b). (b) alone trades
the rejection problem for a noise problem, so (a) is still needed to cut
the warnings, with or without (b).

Q10, Q11 and Q12 are resolved, see docs/DECISIONS.md D13, D14 and D12.
D13 (the NFR2 re-scope) was accepted on 2026-11-19. It still changes a
requirement set in the approved Phase A book, so the deviation and its
rationale belong in the Phase B book and the defense slides, stated
outright. No open question remains.

Q13 is RESOLVED, see docs/DECISIONS.md D20. The user approved adding the
screen on 2026-11-22 and it is built, with a live listener so an orphaned
draft surfaces by itself. Original question kept for the record.

Q13 (found in Step 4.3, blocks nothing yet but affects FR5) - No step builds
the teacher dashboard. `/teacher/dashboard` is a Step 4.1 stub and Steps 4.4
to 4.6 cover the student surface, telemetry and the bot, so the screen a
teacher lands on after login is never implemented. Two consequences. First,
a teacher has no way to find a module they created: the Review Dashboard is
reachable only by moduleKey, which only the Goals screen knows, and only for
the run that just finished. Second, it makes the orphan module from Step 4.2
unrecoverable: when a generation succeeds on the server but the client has
already given up, the draft is persisted and nobody can ever reach it. A
drafts list on the teacher dashboard fixes both at once and is the obvious
home for it. Asking rather than building it, because adding a screen the
guide does not list is a scope change, not a detail.

