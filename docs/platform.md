# Contributor platform and study operations

The `/platform` API adds discovery, contributor-owned evaluations, resources and
support information around the existing Arena and scorer engines. Existing
human battles, Elo updates, submissions, skill imports and Auth0 authentication
remain authoritative. No demonstration scores are seeded; model suggestions
come only from real results (see *Model suggestions and the model assistant*).

## Discovery and permissions

`GET /platform/options` supplies tasks, input/output languages, flat context
tags, method labels and operator AI limits. Both `GET /platform/evaluations` and
`GET /platform/discovery` accept `q`, `task`, `input_language`, `output_language`,
`method`, repeated `tag`, `limit`, and `offset`. Repeated tags use **AND** matching
and preserve commas within a text title. Discovery defaults to evaluations that
have an actual ranking. `mine=true` requires authentication.

Both lists are paged by the server: they filter and sort first, then return
`limit` evaluations from `offset` as `items`, with the `total` number of matches.
`exclude` leaves one evaluation id out of `items` and `total`, for a page that
already shows that evaluation above the list.

`GET /platform/evaluations` also accepts `per_method=true`, which lists an
evaluation once for each of its methods with only that method's results, and
`unranked_only=true`, the opposite of `ranked_only=true`. The Leaderboards page
uses `ranked_only` with `per_method` for its rankings (`top_performing.method`
tells which one an item is), and `unranked_only` for the evaluations below them.

Every evaluation has independent `participant_access` and `result_visibility`
(`public` or `team`). A draft is visible only to its owner or an administrator.
Public scores do not expose a team's input texts, skill files, reference answers
or detailed judging evidence. The same guards also cover the older Arena,
benchmark, result and download routes. Team membership accepts an existing
username or email; ambiguous case-folded usernames are rejected.

Public terminology: an evaluation uses one grading method and may use a shared benchmark or custom test material. Buddhist Knowledge (`question_answer`) and Buddhist Translation (`translation`) are the first two task options. Other tasks support project workflows, including OCR, transcription and TOC extraction. A comparison is an individual pairwise assessment. Legacy API field names and routes remain unchanged.

The methods are `human` (**Human grading**), `ai` (**AI grading**) and `script`
(**Rule-based grading**). Human and AI ratings never share votes. AI leaderboards use
one completed run on the current dataset version; explicit historic run IDs can
also show budget-stopped partial runs with their completion counts. Script rows
refer to one fixed benchmark and scorer. Missing sample counts and costs remain
null, rather than being presented as zero observations.

Top-performing means the first actual row in that scoped ranking. Best value
(shown as "Most efficient") requires at least two models within 50 Elo of the leader, each with at least ten
votes and ten separately generated, priced answers; it selects the lowest mean
answer cost. Reusing an answer in multiple AI pairs does not create additional
cost samples. Judging costs are excluded from model answer costs. Uploaded
script predictions have no measured inference cost, so no best-value claim is
made for them.

## Studio workflow

An authenticated contributor can `POST /platform/evaluations`, edit a draft with
`PATCH /platform/evaluations/{id}`, then publish it through `POST /{id}/publish`.
Voting needs instructions or a GitHub skill and at least two candidate models.
Publishing pins imported skills and creates a real Arena challenge/model pool;
it does not call inference. `GET /platform/models` exposes the configured model
catalogue to contributors. Published task/languages/methods/model pool and
instructions are immutable; a changed setup requires a new evaluation version.

A script-scoring draft can keep its scoring method before any files are attached:
`scorer` is `{"name", "params"}` from `GET /scorers`, accepted on create and patch
and returned to managers. Unknown scorers and invalid parameters are rejected, and
missing parameters get the scorer's defaults. Once a benchmark is attached, `scorer`
reports that benchmark's own scorer and can no longer be changed. Migration
`a5c8e1f3b7d9` adds the nullable `platform_evaluation.scorer` column.

Rule-based grading uses `POST /{id}/benchmark` with multipart `inputs_file`,
`ground_truth_file`, optional `media_archive_file`, `category_id`, `scorer_name`
and JSON `scorer_params`. The existing scorer validation and dataset builder
run before the benchmark is attached. All platform objects remain private at
rest. Platform benchmarks are excluded from the legacy automatic public GitHub
sync queue.

### Exam papers

A paper (`platform_paper`, `service/papers.py`) holds questions, with or
without the correct answers. It knows nothing about AIs, grading or cost.

- `GET /platform/papers` lists your papers, then those shared with everyone.
- `POST /platform/papers` (form fields `setup` as JSON, `questions_file`,
  `media_file`), `GET`, `PATCH` and `DELETE /platform/papers/{id}`, and
  `POST /platform/papers/{id}/questions`, which makes the next version, with an
  optional `note`.
- A paper of page images or recordings may be saved before its correct texts
  exist. Its table needs only `file`; `answer` and `set` (`practice` or `test`,
  empty means `test`) are optional. The zip file is always checked.
  `answered_count` says how many test examples have their text and
  `practice_count` how many examples are for practice. No test can start until
  every test example has its text, and there is at least one. Practice examples
  and their files are never copied into a test.
- `POST /platform/papers/{id}/answers` (form fields `answers_file`, `note`) adds
  or corrects those texts, matched by `file`, as the next version. An empty cell
  changes nothing, and neither the files nor the examples that the table does
  not name are touched. An unknown file is refused with its row, and a table
  that changes nothing answers 409.
- Recordings longer than 60 seconds are refused by name when they are uploaded.
- AIs write drafts of the texts (`service/drafts.py`; tables
  `platform_draft_run` and `platform_draft`), for the owner only. A draft never
  becomes a correct text, and no response says which AI wrote one.
  `GET /platform/papers/{id}/drafts/options` lists the AIs with the highest cost
  of each. `POST /platform/papers/{id}/drafts` starts chosen `model_ids` on
  `files` (`practice` or `all`), or with `again` only the drafts that are
  missing; it is refused when it could cost more than `max_usd`. `POST .../stop`
  lets no further call start. `POST .../file` takes the texts of an AI that is
  not on OpenRouter. `GET /platform/papers/{id}/drafts` gives the progress.
  Administrators use the site's key, within the `PLATFORM_AI_*` limits that AI
  runs share; others need an own OpenRouter key. The worker starts with the AI
  voting worker's switches.
- People correct the drafts (`service/corrections.py`; tables
  `platform_paper_text` and `platform_paper_checker`). `GET .../texts` lists the
  files with their state, `GET .../texts/item?file=` gives one text and
  `GET .../texts/media?file=` its recording or image. `PUT .../texts` keeps one
  text of the owner (`started`, `done` or `unclear`); it needs the `revision`
  that was read and answers 409 to an older one. `POST .../checkers` lets a
  second person check finished texts of others with `POST .../texts/check`; that
  person gets the files and texts, but no drafts and nothing else of a private
  paper. `POST .../texts/publish` puts the finished texts into the paper as its
  next version; a text on which two people differ waits. Files that cannot be
  understood (`unclear_count`) count for nothing and never go into a test.
  `GET .../texts/results` is the early ranking, the only place with the names of
  the AIs. `writing_rules` is a field of the paper, for its owner and checkers.
- For questions and translations the same endpoints let AIs answer
  (`papers.ANSWER_KINDS`): every AI answers every question once, `file` is the
  id of the question, and `POST .../drafts/file` takes the columns
  `question` (its words or its id) and `answer`. Experts grade the answers (`service/grades.py`; table
  `platform_answer_grade`). `POST /platform/papers/{id}/graders` invites one,
  who can then read `GET .../grades` and `GET .../grades/item?question=` and
  save with `PUT .../grades`: for each answer a `score` (0 to 100), a `verdict`
  (`correct`, `partly`, `wrong`), a `note` and `marks` on selected words, with
  offsets in Unicode characters. A grade counts once it has a score and a
  verdict; an older `revision` answers 409, and then nothing is saved. Experts
  see neither the correct answers, nor the names of the AIs, nor the grades of
  others. The owner reads everything in `GET .../grades/notes` and the scores of
  the AIs in `GET .../grades/results`. Graded answers that came as a file
  cannot be replaced.
- Graded answers become the answer key (`service/answer_key.py`; table
  `platform_key_answer`). `POST /platform/papers/{id}/key` proposes an answer to
  every graded question without one: the best graded answer, which a `model_id`
  corrects with the experts' notes (at most `max_usd`; `GET .../key/options` has
  the prices), or without a model as it is. The model returns only changes, and
  each is kept with its note. `PUT .../key` confirms or fixes one answer, with
  its `tradition` and `guide` (`must`, `wrong`, `sources`); an older `revision`
  answers 409. `GET .../key` and `GET .../key/item?question=` give an expert
  only the questions they have graded. `POST .../key/publish` puts the confirmed
  answers, and no others, into the paper as its next version: the first is the
  `reference`, `accepted` has all of them with who confirmed them and when, and
  `guide` the guide. All three are private. In a test an AI judge that may read
  correct answers gets them as one text.
- Graded answers also become multiple choice (`service/choices.py`; table
  `platform_choice_question`). `POST /platform/papers/{id}/choices` starts a
  `purpose`: `choices` makes one to three questions from each open question
  with a confirmed answer and an answer that every expert called wrong;
  `giveaway` shows the choices without the question to four AIs in three
  orders; `rewrite` words those again that the AIs guessed more often than by
  luck (one-sided binomial test, 5%). A wrong choice needs exact words of a
  wrong answer, never of a partly correct one. `PUT .../choices` confirms one
  question; choices can be corrected or removed there, not added.
  `POST .../choices/publish` puts the confirmed questions that are not guessed
  into a paper of kind `letters` whose `made_from` names this one, or into its
  next version. Each of its cases has a `group` (the open question) and
  privately `made_from` (the point, and the AI behind each choice).
- Questions of one `group` count together as one in the score
  (`service/question_groups.py`): the headline is the average over the groups,
  and `score_details.groups` says how many there are.
- An AI judge can grade single answers (`service/answer_judge.py`; tables
  `platform_ai_judge` and `platform_judge_grade`). `POST
  /platform/papers/{id}/judge` with the purpose `trial` lets a `model_id` grade
  up to 100 answers that people graded, at least 20. It gets the question, the
  answer and the `guide`, and the correct answers only with `with_key`; never
  the grades of people or the names of the AIs. Answers that became the
  correct answer are not in the trial. `GET .../judge` shows the agreement;
  answers on which people differ are counted apart. `POST .../judge/use` turns
  the judge on and needs the numbers the owner saw. Then the purpose `judge`
  grades all other answers. A new version of the paper needs a new trial.
  Grades of a judge are never mixed with those of people: `graded_by` is `ai`
  or `people`. Only the owner sees any of this.
- Such calls to AIs (`service/tasks.py`; table `platform_paper_task`) use the
  worker, the limits and the payer of the drafts. `platform_draft_run.purpose`
  says what a run is for, and each row keeps exactly what was sent.
- The owner sees every version in `versions` and reads the questions of one with
  `GET /platform/papers/{id}/versions/{version}`. Zip files of older versions
  are not kept. Deleting a paper deletes its versions.
- `POST /platform/evaluations` with `paper_id` copies the questions, the kind
  of work and the languages into a draft. Later changes of the paper never
  change that draft, and it can still be edited when the paper is unfinished
  again.
- A private paper answers 404 to everyone but its owner and administrators.
  Only they read the correct answers or may use them in a test. A test that
  someone else makes from a shared paper is saved without them.
- The kind of answer decides who can grade (`grading` in every response):
  a program only for letter choices, page images, recordings, text correction
  and cutting a text into parts, and only with the correct answers.

## People and an AI judge on the same answers

`methods: ["human", "ai"]` sets `shared_answers`. The questions are fixed when
the test is published. The first AI run that saves every answer becomes
`shared_run_id`; people then compare those saved answers, with no model call
and no charge, and every later run judges them too. Before that,
`POST /arena/battles` answers 409. Pairs with an empty answer are never given.

Until the test is archived, only those who manage it see which AI gave an
answer, the judge's choices or the run's details (`access.grading_is_blind`).
Results stay separate: `method_results` has one entry for each way of grading.
A program is never combined with another way of grading.

## Questions and answers in Tibetan and English

Human grading on Buddhist Knowledge (`question_answer`) with Tibetan or English
questions is kept in both languages. Publishing, or accepting new questions,
translates each question into the other language in the background
(`arena_question.text_en` or `text_bo`). Models are given the English version and
answer in English; both answers are then translated into Tibetan
(`battle.output_a_translated`, `output_b_translated`). New battles answer 409
while the first questions are still being translated. A failed translation never
blocks voting. `POST /{id}/translate-questions` (owner or admin) translates the
questions of an older challenge and retries failed ones; earlier answers are not
translated.

`GET /{id}/evidence?method=human` gives questions as `input_en` and `input_bo`.
With `case_id`, the owner and admins also get the answers of battles already
voted on, in both languages and without the voter. Nobody else does, because the
answers name their models.

`POST /{id}/contributions` accepts a UTF-8 JSONL/JSON/CSV/text file up to 2 MB
(at most 1,000 cases per upload), or text. A case contains `id`, `input`, optional
`reference`, optional flat `tags`, and optional private `metadata` (up to 32 KB).
Voting inputs are bounded to 2,000 characters; provided voting references to
32,000. Source document IDs, translation method, human-review status and similar
provenance belong in `metadata`. Candidate prompts and `/dataset` input exports
contain only input text or `id` plus `input`. Benchmark ZIP exports include only
the legitimate `id`, `input`, `media` fields. References and provenance remain in
the private dataset snapshot.

Contributions start as pending. An owner/admin calls
`POST /platform/contributions/{id}/review` with `decision: accepted|rejected` and
a note. Acceptance creates an immutable dataset version. Duplicate IDs with
changed contents are rejected. Script and reference-mode AI cases need reference
answers before acceptance. Existing locked script benchmarks are never changed.
`POST /{id}/next-version` creates an idempotent draft using the reviewed cases
and, for rule-based grading, a new benchmark with the same scorer. Old files and
scores stay attached to the old version.

## Model suggestions and the model assistant

Step 3 of the Studio form offers a chat, the **model assistant**, that asks
where the questions come from, then suggests models to compare and, for AI
grading only, judges. Rule-based grading has no model step and no assistant.
The user ticks what to keep and adds it to their list; the form's own search
("Find them yourself") stays beside it.

- `POST /platform/model-suggestions` is the deterministic engine
  (`service/model_advisor.py`); no LLM decides. Candidates are the user's
  offered text models (with tools when the skill runs scripts). Evidence is each
  model's place in the rankings of published evaluations **whose results the
  user may see** — never drafts or team-only results — as a percentile,
  weighted by similarity and by `min(1, votes / 30)`. Similarity tiers, closest
  first: `source` (same task, languages, subject and tradition or textbook
  tradition), `tradition` (same task and languages, tradition or subject),
  `languages` (same task and languages), `input_language` (any task). The
  closest tier with evidence is returned as `evidence_tier`.
- Contestants (default 6): top-ranked models, at most two per model family
  (the id's prefix), one **specialist** for the draft's languages (a configured
  model's `specialist_languages`), the **cheapest** model as a baseline, and a
  **newcomer** released in the last 60 days with little evidence. `goal`
  `best | field | cheap` and `budget_usd` change the choice.
- Judges (AI grading only): three OpenRouter models from families **no
  contestant belongs to**, each from a different family.
- Every item carries a `tag` and a `reason` `{code, params}` built from real
  numbers (rank, evaluations, votes); with no evidence the reason says so.
- Source details stay free text. `platform_evaluation.source_keys` holds
  lower-case English keys of tradition, subject, textbook tradition and class
  (e.g. དགེ་ལུགས་ → `geluk`), written in the background after a save. Latin
  text is folded without a model; other scripts go to the assistant model,
  falling back to the folded text. `python -m service.source_keys` backfills.
- `POST /platform/model-assistant` (`service/model_assistant.py`) is
  stateless: the request carries the draft, the UI `locale` and at most 20
  messages (16,000 characters), and gets `{reply, choices, suggestion,
  source_details}`. The LLM reaches the engine only through tools
  (`suggest_models`, `explain`, `save_source_details`, `respond`; at most four
  calls a reply), and `suggestion` is always the engine's last result, so the
  chat cannot add a model. The platform pays: `ARENA_ASSISTANT_MODEL`,
  `ARENA_ASSISTANT_DAILY_MESSAGES` per user (admins exempt) and
  `ARENA_ASSISTANT_MONTHLY_USD` for everyone, counted in
  `model_assistant_usage`; past either cap it answers 429, and a provider
  failure answers 502, with the pickers still usable.
- Not yet: a pilot run before the full run, and ranking judges by agreement
  with human votes (no evaluation has both kinds of verdict yet).

## Human battle generation settings

Human battles retain their original 4,096-token, temperature-zero settings with
model-default reasoning unless the operator opts into a different configuration.
`ARENA_HUMAN_MAX_TOKENS` accepts an integer from 256 through 16,384; unset or empty
keeps the legacy cap. `ARENA_HUMAN_REASONING_OVERRIDES` accepts a JSON object keyed
by exact model ID, with only `reasoning_effort` and boolean `reasoning_enabled`.
The effort accepts `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or
`null` to omit that parameter. Models without an override retain model-default
reasoning. Invalid operator settings reject a new battle before queueing or
inference and do not consume a daily battle slot.

Both sides' effective settings are saved when the battle starts, before either
provider request. The worker uses that snapshot even if environment settings
change while the battle is queued. The nullable `battle.generation_settings`
audit field is returned only by administrator oversight responses; ordinary
voters and the blind open-battle endpoint never receive it. Legacy rows with no
snapshot continue using their historical defaults. Translation helpers and the
AI grading configuration are independent.

Migration `b8d2f4a6c0e1` adds only this nullable audit column; historical battles
and ratings are unchanged. Study export checks only whether a battle ID exists,
so a prompt-based private study created before this column can still be exported
without modifying its database. Apply the migration before serving new human
battles with the updated application.

## AI run protocol

Owners/admins submit `POST /platform/evaluations/{id}/runs`:

```json
{
  "budget_usd": 5,
  "max_pairs": 400,
  "judge_model_ids": ["provider/verified-judge-id"],
  "rubric": "Assess factual accuracy, source fidelity and justified nuance.",
  "reference_mode": "blind",
  "generate_all_answers": true,
  "request_id": "a-unique-idempotent-request"
}
```

The judge IDs above are placeholders. Select real offered models from the
catalogue. Judges must be independent of the contestant pool. Runs support up
to 20 candidates, three judges, 10,000 pairs and 2,000 unique candidate answers.
`GET /platform/options` returns actual operator caps, including the monetary cap.

`POST /{id}/run-estimate` accepts the same body and makes no inference calls. It
returns unique/cached answer counts and conservative price/output-cap ceilings;
these are planning bounds, not a predicted bill. Actual charges come from each
provider response. The provider price snapshot is retained with the run.

Each input/model answer is generated once and cached. For 15 candidates and 50
questions, the balanced plan's first 400 pairs cover all 750 unique answers; a
full round robin contains 5,250 pairs. `generate_all_answers=true` explicitly
generates the full question-by-model set even for a smaller pair plan. Candidate
and judge calls use temperature zero, low reasoning effort where supported and
excluded reasoning text. Candidate answers default to a 2,048-token cap; an
operator can choose 256–16,384 tokens. Judges retain their 2,048-token cap.
`PLATFORM_AI_ANSWER_REASONING_OVERRIDES` optionally maps candidate model IDs to
`reasoning_effort` (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or
`null`) and/or boolean `reasoning_enabled`. Unknown fields and invalid values
fail configuration before inference. `null` omits the effort parameter; it does
not select the default `low` value. These overrides never apply to judges.

Settings are resolved once while preparing the run, then saved as
`generation_settings.answers`, `answers_by_model`, and `judges`. The candidate
fingerprint includes each model's effective configuration. Changing the process
environment cannot change a queued run or silently make a differently configured
answer set reusable. The supported judging length is also saved in
`answer_max_characters`: the larger of 16,000 characters and eight times the
candidate token cap. Full paid answers and their costs are retained; an answer
beyond that explicit limit is not silently truncated or ranked.

A provider-completed response with no visible text is an observed candidate
outcome, not an invented answer or a reason to retry. New runs snapshot
`generation_settings.candidate_outcome_policy=buddhist-ai-candidate-outcomes-v1`.
The actual output remains empty; saved usage includes `outcome` (`visible_answer`
or `no_visible_answer`), `outcome_policy`, and the provider's optional
`finish_reason`, `reasoning_tokens`, and `generation_id`. Missing finish/billing
evidence or an interrupted/error response remains a failed call. The gateway
raises a distinct `ModelGatewayNoVisibleAnswer` for confirmed completed empty
responses. Most often a thinking model spent its whole `max_tokens` on hidden
reasoning (finish reason `length`). In human grading such a side, where it calls
its model directly, is asked once more with lighter reasoning (`reasoning_effort`
one step down to `low`, then `minimal`, then `none`; not retried where reasoning
is already off). Funded battles reserve both calls. Both calls' usage and charge
are kept, and `battle.finish_reasons` records each call's finish reason for
admins. If a side still has no visible text, nobody is asked to vote on it: the
battle goes straight to `voted` with `auto_result=no_visible_answer`, the model
with no answer loses (**Both are poor** if neither answered) and the ratings move
as for a vote. It is not the starter's vote: it is left out of their vote count,
their evaluator count, their questions done and their daily limit, and they are
given that question again with another pair. Its answers are not translated. The
voting page says why and starts the next question. Genuine provider failures,
interruptions and timeouts still fail the battle and cancel an in-flight peer; a
retry that fails keeps the billed empty answer, with its cost settled as uncertain.
AI judges must still return a valid JSON verdict. The AI run's `answer_count`
counts cached outcomes, while `visible_answer_count` and
`no_visible_answer_count` distinguish their kinds.

The `buddhist-ai-pairwise-v2` judging protocol explicitly treats an empty response
as no answer and instructs judges to return `both_worst` when both are empty.
It compares the actual response quality and does not automatically prefer a
harmful nonempty response. This policy changes no candidate generation settings
or answer fingerprint. An operator adopting it for an already paused study must
record its instructions/protocol/rubric hash before the first comparison in both
paired arms. Existing judge evidence must never be silently rewritten.

Candidate output, usage and cost are committed atomically. The internal
`reconcile_candidate_completion` helper can record an operator-verified provider
receipt for a paused original run before judging. It requires a generation ID,
rejects conflicting or reused receipts, and makes exact replay a no-op. It never
calls a provider, requeues work or clears unrelated billing uncertainty. There
is no public reconciliation endpoint. Explicit continuation still needs budget
admission and operator review of any unknown provider charges.

To compare blind and reference-based judging, create two evaluations with the
same questions/IDs, instructions, languages and candidate models. Run the first,
then select it using `GET /{id}/reusable-runs` and submit the second with
`source_run_id` and the source's exact `max_pairs` count. Both runs then use the
same answer bytes and the same pair/display order. No replacement contestant
calls are silently issued. Only reference-mode judge payloads contain human
reference answers; contestants and blind judges never receive them.

Every newly queued judge also receives the exact candidate task instructions as
a quoted JSON string of historical context. This gives the judge the same
source, school, language and task framing the candidates saw. The quoted text is
explicitly context, not a command to the judge or proof that an answer or citation
is correct. Estimates include these bytes. Already queued and historical runs
retain their snapshotted judge instructions and hashes.

A failed or cancelled run can supply a complete saved answer set for a **new**
judging run. The source and its original answer run must both be stopped; every
required answer, its actual text hash, and the aggregate content hash must match.
Incomplete, changed, unhashed or active caches are rejected before inference and
omitted from the reusable-answer selector. Reuse keeps the original source status,
paid history, answer identities and billing uncertainty; it never retries missing
responses or silently resumes the earlier judging run.

Audits retain input/prompt snapshots, model IDs and served provider/model IDs,
generation settings, judge instructions, rubric/protocol versions, reference
hashes, answer configuration/content hashes, randomized display order,
verdicts/reasons, token usage, recorded charges, failures and timestamps. Detailed
audits and cost estimates include `prices`: per-token input/output ceilings and
the exact per-model routing policy sent to OpenRouter.
`GET /platform/runs/{id}` returns detailed evidence only to authorized material
viewers. Public-score/private-material viewers receive aggregate progress/costs
with `details_withheld=true`. `POST /platform/runs/{id}/cancel` stops admission of
new calls and allows in-flight calls to finish so their outputs and charges can
be recorded.

The worker claims jobs with PostgreSQL row locking. It uses up to four concurrent
calls by default, independent database sessions, bounded work admission and a
shared per-run reservation for each conservative call quote. Pending quotes wait
for in-flight charges to settle instead of spending the same remaining dollars.
Provider failures are never automatically retried. Unknown billing sets
`cost_complete=false`; the admission ledger conservatively reserves that run's
full budget. Worker recovery repeatedly detects heartbeats older than six
minutes and marks interrupted work failed. Candidate and judge charges are
reported separately, including for cancelled/failed runs.

Explicit operator continuation reuses each saved `(run, comparison sequence)`.
Completed comparisons and valid per-judge votes are skipped after checking the
original question, model pair, display order, cached output/usage and recorded
request hash. Saved verdicts are already normalized to the original model sides
and are never swapped again. Charged invalid responses stay in the audit; an
explicit later attempt may add a valid verdict, but each judge contributes only
one valid vote. Progress counters count distinct current comparison states.

Before a judge call the comparison is durably marked `calling`. Its finished
response, token usage, charge and normalized verdict (or charged invalid output)
are then committed together. An interrupted `calling` checkpoint becomes
`uncertain`; a worker cannot silently repeat it. Provider billing and the
checkpoint must be reconciled before an operator explicitly admits the remaining
work under the budget limits. Recovery never requeues work, never clears
`cost_complete=false`, and never discards a completed in-flight result. There is
currently no public resume endpoint: a future owner action must enforce these
billing checks and reserve the run's remaining budget before queuing it again.

Every AI candidate and judge request enforces its saved token prices through
[OpenRouter's provider price caps](https://openrouter.ai/docs/guides/routing/provider-selection#max-price).
The gateway converts USD per token to USD per million tokens for `max_price`,
sets the maximum fixed request fee to zero, sorts eligible routes by price and
disables provider fallbacks. A missing eligible route fails without retrying at
a higher price. This matters because a catalogue minimum alone does not constrain
which provider serves a request. Missing or malformed reported cost is unknown
billing, never a measured zero. If a completed charge exceeds its reservation,
the worker records the real charge/output and stops further calls while accounting
for already in-flight work.

Configured non-OpenRouter adapters currently cannot enforce remote price
ceilings, so bounded AI runs reject those models before queueing. Their existing
human-voting calls are unchanged. Request price caps cannot replace a provider's
own account spending limit or guarantee that an external provider bills correctly.

### Operator settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `ENABLE_BACKGROUND_WORKERS` | `true` | Start legacy and AI workers at API startup |
| `ENABLE_AI_VOTING_WORKER` | `true` | Enable the AI queue worker when background workers are enabled |
| `PLATFORM_AI_CONCURRENCY` | `4` | Concurrent calls per claimed run, between 1 and 8 |
| `PLATFORM_AI_ANSWER_MAX_TOKENS` | `2048` | Candidate output cap, integer 256–16,384, saved before inference |
| `PLATFORM_AI_ANSWER_REASONING_OVERRIDES` | `{}` | Operator-only JSON map of candidate model IDs to reasoning effort/enabled settings |
| `PLATFORM_AI_MAX_RUN_BUDGET_USD` | `10` | Run cap, never above the API maximum of 100 |
| `PLATFORM_AI_MONTHLY_BUDGET_USD` | `100` | AI-run admission cap for the UTC calendar month |
| `PLATFORM_AI_DAILY_BUDGET_USD` | `10` | UTC daily platform admission cap |
| `PLATFORM_AI_USER_DAILY_BUDGET_USD` | `5` | UTC daily contributor admission cap |
| `ARENA_COMPLETION_TIMEOUT_SECONDS` | `120` | Production completion transport deadline, integer 30–300 seconds |
| `AUTO_CREATE_SCHEMA` | `true` | Compatibility startup behavior; use `false` with deployment migrations |

Queued/running reservations remain counted across day/month boundaries. Finished
spending is conservatively attributed to completion time; a cost-incomplete
finished run reserves its full budget for that completion period. These caps
govern AI grading runs, not the legacy human-battle account's external spending.
Set provider-side spending limits as the final account-wide safeguard. The
Support page's manually verified balance is a separate reported snapshot, never
an assumption that a monthly commitment remains unspent.

The production routing factory applies `ARENA_COMPLETION_TIMEOUT_SECONDS` to
OpenRouter and configured inference providers. This changes waiting time only;
it does not alter prompts, token caps, reasoning settings, price ceilings or
answer-reuse fingerprints. The 300-second maximum remains below the existing
six-minute AI stale-run recovery and ten-minute human stuck-battle thresholds.
Cancellation still closes the provider connection promptly. Standalone operator
code that constructs an adapter directly must supply its own constructor timeout.

Run one Uvicorn process per API instance; `python main.py` now honors `PORT`
(default 8000) with development reload disabled. PostgreSQL-backed AI claims
and global budget admission support multiple API replicas. Legacy battle and
submission jobs are enqueued to the request's process and their status is read
from the shared database; those pending queues can still be lost on a process
restart, and queue/cache monitoring is per process. One instance is simpler to
operate, rather than an absolute requirement of the new AI worker. For an
offline/test process set both `ENABLE_BACKGROUND_WORKERS=false` and
`AUTO_CREATE_SCHEMA=false`. Instantiating `AiVotingWorker` and explicitly calling
`drain()` uses the same implementation without starting an API server. SQLite is
supported for isolated single-coordinator study execution and tests; production
admission/claim concurrency uses PostgreSQL.

## Migrations and real study transfer

Existing deployments run `alembic upgrade head`; the new additive revision is
`a7f1b3c5d9e2` after `e3c7a9f1b5d2`. It only adds platform tables and preserves
legacy data. Historical earlier migrations assume a pre-existing legacy schema.
For a genuinely empty new database, explicitly run:

```sh
python scripts/bootstrap_database.py --empty-database
```

This checks that **no tables exist**, creates the current schema and records its
Alembic baseline in the same connection. It refuses an existing database rather
than silently stamping it. It creates no accounts or evaluation records.

To import curated question files as Studio drafts:

```sh
python scripts/import_platform_evaluations.py \
  --owner-id EXISTING_ACCOUNT_ID --manifest study.json --cases questions.jsonl
```

The manifest contains a stable `study_id` and an `evaluations` array of normal
evaluation-create bodies. `--accept-cases` explicitly records the named owner's
review; otherwise cases stay pending. All evaluations remain drafts. Repeated
identical imports are idempotent; changed content requires a new study ID.
No Auth0 identity is fabricated and no inference is started.

Actual runs executed in a private study database can be moved into the app
without generating or judging again:

```sh
# DATABASE_URL selects the source database.
python scripts/transfer_platform_study.py export \
  --owner-id EXISTING_ACCOUNT_ID --evaluation-id EVALUATION_UUID --output study-evidence.json

# DATABASE_URL now selects the migrated destination database.
python scripts/transfer_platform_study.py import \
  --owner-id EXISTING_ACCOUNT_ID --bundle study-evidence.json
```

The exporter follows parent/reference-run dependencies, preserves real record
IDs, and writes a private file with a SHA-256 checksum. The bundle contains
private questions, reference answers and audit material: keep it outside public
source repositories. Import requires that same verified owner and any attributed
team accounts already exist, runs atomically, does not overwrite existing rows,
and is idempotent for an unchanged bundle. Shared model display names are left
as configured in the destination. No model/provider call occurs. A checksum
checks integrity, not external authentication; import only a trusted study
bundle. Active jobs, script/skill storage dependencies and human arenas already
containing votes require a separate migration and are refused.

Before writing any rows, import checks that every evaluation, arena, run and
dataset-version relationship resolves inside the same bundle. An unrelated row
already present in the destination cannot satisfy a missing study dependency.
Registered author/team accounts and shared model identities are the explicit
exceptions; their ownership or metadata is not reassigned. Duplicate identities,
dependency cycles and unattached arenas are rejected during this preflight.

For an initial publication while a private study is active, export with the
explicit `--metadata-only` flag. This transfers evaluation configuration and
reviewed cases but **no runs, answers or results**; it never presents queued
work as completed. A later full bundle adds actual finished evidence without
replacing those records. The export command reports both `bundle_sha256`
(the internal manifest integrity check) and `object_sha256` (the exact file
bytes used by the deployment importer).

Keep the imported evaluation configuration unchanged until the full evidence
append: even an intervening name, access setting or update timestamp causes an
intentional conflict instead of an overwrite. A later full bundle may include
a failed pilot, a fresh completed blind run and its paired reference run; their
statuses, usage, outputs and source-run links are retained as recorded.

### Optional private S3 deployment import

An operator who can configure the service but cannot run a shell can opt into
the same importer at application startup. Leave these variables absent for
normal startup; the default performs no import or object-storage access:

```env
PLATFORM_STUDY_IMPORT_KEY=evalai/private/platform-study-imports/unique-study.json
PLATFORM_STUDY_IMPORT_SHA256=EXACT_OBJECT_SHA256_FROM_EXPORT
PLATFORM_STUDY_IMPORT_OWNER_ID=EXISTING_VERIFIED_ACCOUNT_ID
```

Use the existing configured S3 bucket/credentials and a private object within
that dedicated prefix. The importer reads at most 128 MB, verifies the exact
object digest and the bundle's internal checksum, requires existing attributed
accounts and imports atomically under a PostgreSQL advisory lock before any
worker starts. Replica startups are serialized and repeat imports are
idempotent. A configured validation/import failure fails startup with a
nonsensitive error. There is no public HTTP endpoint, arbitrary URL, command,
SQL or model call. Remove the import variables after verifying the intended
records; later imports use a new immutable object/hash.

Deploy privacy-aware code to **all replicas with import disabled first**, then
activate these variables in a subsequent deployment. An old replica during
the initial rolling release still has the old public legacy routes and must
not serve newly imported private evaluations.

The existing native build command can retain `pip install -r requirements.txt`
when the operator sets `PIP_BUILD_CONSTRAINT=deploy/build-constraints.txt`.
This checked-in constraint supplies `setuptools<81` to isolated source builds,
including the pinned pyewts package. It is a build setting, not a runtime
dependency pin. The repository Dockerfile/CI pass the same build-constraint file.

## Resources and support

Resources include curated projects, tools, datasets and guides. Every entry,
curated or suggested, is a row in `platform_resource_suggestion`. Authenticated
suggestions are pending until administrator review; accepted records appear in
the public directory. Administrators manage entries on the Resources page:

| Route | Effect |
| --- | --- |
| `GET /platform/resources/manage` | Listed and archived entries, with who last changed them |
| `POST /platform/resources` | Publish an entry without review |
| `PUT /platform/resources/{id}` | Replace an entry's content, or fix a pending suggestion |
| `PATCH /platform/resources/{id}` | Set `status` to `archived` or back to `accepted` |

Migration `c2d7e9f4a1b6` (or the empty-database bootstrap) imports the starting
entries once from `service/data/initial_resources.json`. Later changes to that
file do not reach existing installations. Their readable ids are kept in `slug`.

## Community forms: Report an AI mistake, Get help, card gifts

Three forms feed the administrators' Community inbox (Studio, `?action=inbox`).
Nothing in them is public, except a donor's name after the steps below. No
network address is stored.

| Route | Who | Effect |
| --- | --- | --- |
| `POST /platform/mistake-reports` | anyone | Saves a report (`R-` reference). `may_share` must be true. |
| `POST /platform/help-requests` | signed in | Saves the Get help answers and the plan shown (`H-` reference). |
| `GET /platform/help-requests/mine` | signed in | The person's requests: status and the team's note. |
| `POST /platform/help-requests/{reference}/withdraw` | the requester | Closes the request. |
| `POST /platform/support/gifts` | anyone | Saves the wish and name choice (`G-` reference) and returns `payment_url`. |
| `GET /platform/admin/inbox/summary` | admin | New reports, new requests and recent unpaid gifts. |
| `GET/PATCH /platform/admin/mistake-reports[/{reference}]`, `DELETE …/{reference}` | admin | List, set status (`new`, `read`, `kept`, `not_usable`), delete on request. |
| `GET/PATCH /platform/admin/help-requests[/{reference}]` | admin | List, set status (`new`, `in_contact`, `plan_agreed`, `closed`), note, evaluation. |
| `GET/PATCH /platform/admin/gifts[/{reference}]` | admin | List (`old=true` shows gifts unpaid after 30 days), mark received with the amount in CAD, approve or change the name. |

Limits for the forms without an account: a maximum length for every field and
256 KB for the body; a hidden `leave_empty` field that must stay empty; a total
per 24 hours (300 reports, 100 gifts) counted in the database; and, best
effort, 5 an hour and 20 (reports) or 10 (gifts) a day per sender, counted in
Redis under a salted hash (`PLATFORM_FORM_SALT`) of the first `X-Forwarded-For`
address. Get help allows 5 requests a day per account.

Card gifts are paid on an outside page, `PLATFORM_DONATION_URL` (unset: the
WeBuddhist Stripe payment link; empty: off). The API adds `client_reference_id`
and `locale`; the donor types the amount there. An administrator checks the
payment account by hand and marks the gift received. `GET /platform/support`
lists a donor in `supporters` (name only, never an amount) only when the gift is
received, the donor asked to be named and an administrator approved the name.

`GET /platform/discovery` and `/platform/evaluations` accept `task` more than
once (at most 20). `GET /platform/discovery/tasks` lists the tasks that have a
result a visitor without an account may see, with counts; it is kept for five
minutes.

Support pledges are stored intentions, not payments or
credits. Only an administrator can set a timestamped verified funding snapshot;
after its reset time, remaining/spent figures return to unknown until rechecked.
The legacy diagnostic `/file-upload` route is administrator-only. Participant
files use their purpose-specific validated endpoints.

The `workflows` resource category supports self-contained community setups with
no website URL. Its `workflow` object contains `task`, `input_language`,
`output_language`, `model_ids` (up to 20), optional `prompt`, `skill_urls` (up to
10), `steps` (1–20), optional `evaluation_id` and `notes`. Prompt/steps are stored
as text; nothing is executed or imported automatically. Other categories still
require a URL. Workflows follow the same pending/owner-only suggestion and
administrator-review path, preserving optional license/contact/context tags.

A related evaluation must have public results access before its workflow link
can be published. Public resource reads return `evidence` with `has_results`
based on actual ranking rows and `relationship: author_supplied_link`. A link
does not verify that the shared setup matches that tested evaluation. If the
evaluation later becomes private, the public link/evidence are removed from
the resource response. Community workflows should be labelled shared, rather
than independently verified.

## Verification

The repository's existing fake provider/storage/auth ports keep tests offline.
Run the full suite against a disposable PostgreSQL database with a name that
contains `test`; the harness resets its schema. The local service launcher can
start PostgreSQL/Redis and the test child within one network namespace:

```sh
../.dev-runtime/bin/python scripts/dev_services.py --run .venv/bin/python -m pytest -q
```

Focused platform tests cover private legacy routes, real scorer/dataset
integration, immutable versions, genuine no-data states, moderated resources,
funding semantics, migration/import safety, reference isolation, exact cache
reuse, budget races, in-flight cancellation and unknown billing. There are no
paid model calls in this test suite.
