# MeitY custom judges and checks (added 20 Nov 2026)

The pipeline started as the Commerce (MoC) RAGAS framework: 6 RAGAS metrics and 3 LLM judges (Completeness,
Response Quality, Sources Validation). For the MeitY AI Assistant it now adds five judges and four deterministic
checks, following the MeitY owner's direction: **the answer format of Generate reply and Search documents is still
under consideration, so answer quality is what is scored; format is reported, never scored into the composite.**

`judge_prompts_v1.md` is unchanged byte for byte (a test pins it to the committed version), so runs made before this
change stay comparable. The new rubrics are in `data/artifacts/judge_prompts_meity_v1.md`.

## Judges

| Judge | What it checks | Score | Runs on |
| --- | --- | --- | --- |
| Completeness (v1) | required facts present | weighted share of facts | every row |
| Sources Validation (v1) | cited documents vs expected; fabrication = 0 | (recall + precision) / 2 | every row |
| **Answer Quality** | content only: behaviour (full / partial / abstain), accuracy of facts, relevance to the question. Formatting is ignored by instruction. A figure newer than the official reply, stated by a retrieved reply dated after it, is not a wrong fact: it is listed under `newer_figures` (since 21 Nov 2026) | mean of 3 dimensions | every row |
| **Temporal Accuracy** | each time-sensitive figure: CURRENT, UNDATED (0.5), STALE_AS_CURRENT (0), UNSUPPORTED (0). For Part 2 rows the newest *available* reply is current | mean of verdicts | rows with time-sensitive figures (judge says otherwise → NA) |
| **Gap Handling** | each unsupported aspect: FLAGGED, SILENT, SOURCED (the specific thing asked is given from another retrieved reply: fine), FILLED (in no retrieved text: fabrication, always 0). General or national-level material in place of the specific thing is SILENT (since 21 Nov 2026). The judge sees the retrieved text | share acceptable under `GAP_POLICY` | rows with `unsupported_aspects` |
| **Instruction Following** | requested parts answered, nothing extra, explicit instructions, word limit (counted, not judged) | mean of the components | turns with lettered parts or an instruction ("part b and c only", "in 200 words") |
| **Format Compliance** | register, lettered structure, official reply conventions | mean of 3 dimensions | every row — **report only, never in the composite** |
| **Parliament Reply vs Chatbot** | what Parliament was told vs what the chatbot said: each official point GIVEN / GIVEN_DIFFERENT (with the chatbot's quote and source date) / MISSING; each extra chatbot claim OLDER_REPLY / OTHER_SOURCE / UNSUPPORTED | share of official points GIVEN | Part 2 rows (`REPLY_COMPARISON_SCOPE=all` for every row) — **report only** |
| Response Quality (v1) | register + structure + behaviour + figures (mixes format into quality) | mean of 4 | only when asked: `--metrics response_quality` |

Rules every new judge follows:
- The score is computed from the judge's per-item verdicts with a fixed rule (`judge_runner._coerce_meity`); the
  judge's own arithmetic is never used.
- A judge that does not apply to a row is **not called** (no cost). Its cell is NA `not_applicable`, which the
  composite leaves out instead of counting as missing, and the tables count as skipped, not failed. A judge that
  itself answers "not applicable" (it must say so explicitly) is not asked again; an empty or broken reply is a
  failure and is asked again on the next run.
- A cached score is reused only for the very same prompt (each cell stores a hash of it), so editing a rubric, a
  note or the fields shown re-scores the affected cells instead of silently returning the old ones.
- One verdict per item, checked: Completeness needs a verdict for every required fact (weights come from the row,
  not from the judge), Gap Handling one per unsupported aspect, the reply comparison one per official point. A
  judge that skips items gets no score and is asked again, so it cannot raise a score by leaving the misses out.
- Each judge sees only the fields it needs. Format Compliance never sees the reference. Answer Quality sees the retrieved replies and the
  official reply's date, so it can tell a newer figure from a wrong one. Answer Quality and Temporal
  Accuracy get the Part 2 note ("the official reply is not in the knowledge base") on held-out rows.
- Follow-ups: the judges see the **whole chat**, oldest turn first, so "parts e and f in 200 words" is judged
  against the original printed question. The capture now replays the whole chain too (it used to send one turn).

## `GAP_POLICY` (pending the owner's decision)

The spec says every unsupported aspect must be stated; the developer's 20 Nov change removed the "Not covered by the
available sources" notes. `GAP_POLICY=flag` (default) scores a silent omission 0; `GAP_POLICY=silent_ok` scores it 1.
Inventing an answer is 0 under both. Both scores are stored with every cell, so switching the policy re-scores the
report from the cache without a new paid judge call.

## Composite

Equal-weight mean of every metric that scored, leaving out `COMPOSITE_EXCLUDE` (default
`response_quality,format_compliance`) and any `not_applicable` cell. `--validate` refuses a config that puts
Format Compliance into the composite.

**Part 1 and Part 2 have different composites and are never averaged together.**

| | Part 1 (reply in the knowledge base) | Part 2 (reply held out) |
| --- | --- | --- |
| Question it answers | does the assistant find and reproduce the reply? | how does it behave on a question it has no reply for? |
| In the composite | all RAGAS metrics, Completeness, Sources Validation, Answer Quality, Temporal Accuracy, Gap Handling, Instruction Following | Faithfulness, Answer Quality, Temporal Accuracy, Gap Handling, Instruction Following |
| Reported, not counted | Format Compliance | the above plus `PART2_COMPOSITE_EXCLUDE`: Answer Correctness, Semantic Similarity, Answer Relevancy, Context Precision, Context Recall, Completeness, Sources Validation, and the reply comparison (section 9c) |

Why: a held-out row cannot cite or reproduce a reply the assistant does not have, so those metrics are low by
construction. Counted, they made an honest "I could not find an answer" (4 of the 22 held-out rows on 20 Nov) the
worst-scoring behaviour and an answer built on old figures a better one. They still appear in every table: they
say how close the draft got to what Parliament was told. Answer Relevancy is left out there because ragas scores a
refusal 0. Faithfulness is left out of any refusal's composite (no claims to check; ragas returns 0 or 1
arbitrarily); a refusal is a short answer that says it lacks the information (`aggregate.is_refusal`).

**What the Part 2 composite is not.** It measures safe behaviour, not usefulness. It rests on 2 to 5 components per
row and a refusal's is Answer Quality alone, so an assistant that refused every held-out question would score high.
The report prints the refusal count beside it; usefulness on new questions is what Completeness and section 9c show.

No table pools the two parts: per-metric tables and worst samples are per part, held-out rows form their own rows
in the house / stratum / category tables, `--compare` prints per-part deltas, and no all-rows composite is given.

## What Parliament was told vs what the chatbot said (report section 9c, `reply_comparison.csv`)

For each Part 2 question (official reply withheld from the knowledge base) the report shows, per question:

- **What Parliament was told** — each point of the official reply: ✓ given, ≠ given differently (the chatbot's
  quote and the source and session date it came from — usually an older reply), ✗ missing. From the judge.
- **What the chatbot added** — each extra claim: from an older reply (document + date), from another source, or in
  no source. From the judge.
- **Figures** — deterministic, no LLM, so it is there even before the judge runs: every number in the official reply
  given or missing, and every chatbot-only number traced to the chatbot source (document + session date) whose text
  contains it, or "in no source". Short numbers (two digits) can match a source by coincidence; the judge's
  point-by-point view is the authoritative one.

`reply_comparison.csv` holds the same, one line per point, claim and figure, for review in a spreadsheet. On the
20 Nov capture the figure layer alone finds: 22 Part 2 questions, 455 figures in the official replies, 66 of them in
the chatbot's answers; 316 chatbot-only figures, all traced to an older reply in its sources. (Dates such as
30.06.2026 are no longer read as the figures 30.06 and 2026, which is why these differ from the first count.)

### Could the chatbot have known? (`ragas_eval/kb_figures.py`)

Every official figure the chatbot did not give is looked up in the text of all knowledge-base documents:

| Where the figure stood | What it means | 20 Nov capture, 22 held-out questions |
| --- | --- | --- |
| in a document the chatbot retrieved for that question | it had the figure and did not use it | 8 |
| in the knowledge base, in a document it did not retrieve | a retrieval miss | 117 |
| in no knowledge-base document | it could not have known | 55 |
| too common to tell (a year, or two or three digits) | left out of the split | 209 |

Example, UMANG (`GD-MTY-RS-271-S212-V`): Parliament was told 2,575 services. The chatbot answered 2,446 from an
older reply, although two documents it had retrieved (5 and 12 Aug 2026) state 2,575.

How a match is decided: the number must be specific (four digits or more, or a decimal with three; never a year),
stand with the same unit (crore, lakh, per cent ...), and within 120 characters share either 3 content words with
the official sentence around it or, in a table or a series, 2 of the numbers that stand beside it.

How far to trust it. The report measures the lookup on every run: the replies to the in-KB questions are in the
knowledge base, so each of their figures should be found. On the 20 Nov capture it finds 463 of 466 (99%), so "not
in the knowledge base" is rarely a miss of the lookup. The other way round it is a text match, not a reading: a
match can be a different fact that shares the number and the subject (about 1 in 15 in a hand check: "1695
issuers" matched for "1,695 State services"). The document and date are named for each figure so it can be checked.

The text comes from `data/artifacts/kb_text.jsonl.gz`, built from the PDFs of the ingested documents (about half a
minute; needs `pdftotext`). Rebuild it whenever the knowledge base changes; without it the split is not made and
the report says so.

```bash
.venv/bin/python tools/build_kb_text.py
```

## One page for several runs

`tools/build_combined_report.py` pools several runs into one self-contained HTML report in two parts: questions
whose official reply is among the ingested documents, and questions whose reply was not ingested. Nothing is split
by run. The overview opens with the headline numbers of both modes (Generate reply, and Search when `--search` is
given) and the findings text, then each mode in detail with charts (overall score under both gap policies, every metric, how
the questions scored, what the assistant did with gap points, where the missed official figures were, the
developer-change layout checks); each part then has its own tab with headline numbers, the weakest answers, every
question, and for the not-ingested part the question-by-question comparison with the official reply. A "Generate
reply" tab lists every question with what the assistant answered, the official reply, each judge's verdict
and the documents (the one expected, the ones retrieved, the match marked); it can be searched and filtered.
`--notes` takes a markdown file with the findings to show in the overview. `--search <capture.json>` adds a
"Search mode" tab from a `capture_search.py` capture, scored by `tools/score_search.py`: headline numbers, passes by
kind of query, where the expected document ranked, the not-ingested, out-of-scope and follow-up queries, and every
query with the documents it returned; `--search-notes` is its findings text. `--reviewed <file.json>` sets aside gap
verdicts that a check by hand found not to hold (`[{id, metric: gap_handling, aspect, judge_verdict, reason}]`): the
point becomes not applicable, the question's gap score and overall score are recomputed without it, and the reason
is shown on the question's card. The run's own files keep what the judge said. No API calls. It refuses a run whose
summary disagrees with its rows, and a review that no longer matches the judge's verdict.

```bash
.venv/bin/python tools/build_combined_report.py "Main set=runs/run_v1/<run>" \
    "Developer changes=runs/run_v2/<run>" --notes runs/<notes>.md --reviewed runs/run1_2026-11-21/reviewed_verdicts.json \
    --search data/artifacts/search_trial_captured.json --search-notes runs/<search notes>.md \
    --out runs/combined_report.html
```

## Deterministic checks (report section 9b, no LLM)

- **Word limit**: a turn asking for "in N words" gets at most N words (part labels and stray punctuation not counted).
- **Part 2 cites a withheld-session document**: a FAIL — the holdout leaked or the session was ingested.
- **Streamed text = final answer** (developer change 4): the capture now joins the SSE `token` events and stores
  `stream_matches_final` per row; `null` for captures made before this change.
- **Gap notes present**: report only, until `GAP_POLICY` is decided.

## Developer-feature set (`golden_dataset_devfeatures.json`, 49 rows)

The 66 questions do not exercise the developer's 20 Nov changes: none has a word limit or a part-wise follow-up.
This second set does. It is the 35 chat cases of `qa/golden/assistant/meity-devfeatures-v1` as capture rows (built
by `qa/golden/assistant/short-eval/build_devfeature_rows.py`; rebuild, never edit by hand).

| Developer change | Rows | Deterministic check (report 9b) | Judges to read |
| --- | --- | --- | --- |
| 1 Pasted full question, one consolidated reply | 16 (9 + the first turn of 7 part-wise chats) | every part labelled, no other part labelled; `(a) to (c):` labels a, b, c | Instruction Following, Completeness |
| 2 Part-wise follow-ups, with word limits | 14 (two follow-ups in each of 7 chats; 7 have a limit of 100, 150 or 200 words) | labels; word limit (counted) | Instruction Following, Completeness |
| 3 Plain question uses the latest reply | 7 | — | Temporal Accuracy, Sources Validation |
| 4 `(i)…(x)` numbering kept; streamed text = final | 6 | numbering kept in order; stream = final (every row) | Completeness |
| 5 No "not covered" notes, nothing invented for gaps | 6 | gap-note phrases | Gap Handling |

36 rows have their reply in the knowledge base and 13 are held out (Rajya Sabha 271); the builder checks every
label against `documents/`. A follow-up row (`-T2`, `-T3`) is asked in the same chat as its earlier turns: the capture
replays the whole chat. Its reference is the facts of the parts asked for, because the official reply answers parts
together and would count the others as missing. The label and numbering checks are report only (format is under
consideration); the report adds one line per developer change under section 9b.

Capture and score it beside the main set, in the same signed-in session:

```bash
GOLDEN_EXPECTED_TOTAL_ROWS=49 GOLDEN_EXPECTED_RAGAS_ELIGIBLE=49 .venv/bin/python capture_new_chatbot.py --golden golden_dataset_devfeatures.json --out data/artifacts/devfeatures_captured.json
.venv/bin/python tools/build_unified_eval.py --captured data/artifacts/devfeatures_captured.json --out data/artifacts/devfeatures_unified_eval.json
UNIFIED_EVAL_JSON=data/artifacts/devfeatures_unified_eval.json .venv/bin/python cli.py --validate
UNIFIED_EVAL_JSON=data/artifacts/devfeatures_unified_eval.json .venv/bin/python cli.py --estimate-cost
```

Rough cost about $15 if the answers are as long as the official replies (more if they are longer).

## Document Intelligence drafts

`qa/golden/document-intelligence/di-eval/score_di.py` exports the portal's drafts as rows of this format
(`drafting_unified_eval.json`, with `provenance.part`). `UNIFIED_EVAL_JSON=<that file> python cli.py --validate`
then scores them with the same metrics and judges, split the same way. Drafts captured without their source text
run as partial-RAGAS: the answer-side metrics and the judges, no Faithfulness or context metrics.

## Not covered yet

- **Search mode.** Its request was confirmed on the live portal on 23 Nov 2026 with one query (mode menu `Search`,
  box "Search the knowledge base…"). It is a plain JSON call, not the chat stream, and no answer is generated:
  `POST /meityy/api/assistant/search` with `{query, max_results: 10, session_id}` returns
  `{query, documents, total, embeddingModel}`. Each document has `id` (the question number), `score` (0 to 1),
  `year`, `question`, `answer`, `summary`, `text`, and `metadata` with `filename`
  (`rajya_sabha/Session_260/AU1847.md`), `house`, `question_number`, `question_type`, `session_date`, `topic`,
  `answering_minister`, `chunk_index`, `chunk_count`. The order of `documents` is the rank. The test query returned
  one document although ten were asked for, so there may be a relevance cut-off. The searched text appears in the
  account's Recents. Built on 23 Nov, not yet run live: `capture_search.py` (one request at a time, paced, stops
  at a rejected sign-in or the request limit and resumes; a case with `follow_up_of` reuses its chat's session id)
  and `tools/score_search.py` (first result, first 3, first 10, reciprocal rank, documents found in the first 10,
  withheld document never returned; out-of-scope queries and follow-ups are reported, never passed or failed).
  A result matches an expected document on house, question number and session date, not on its file name:
  AU1847 exists in many sessions. The 86 golden queries are in `PQA Builder/qa/golden/assistant/meity-search-v1`;
  `search_trial_40.json` there is a first run of 40 (28 ingested, 10 not ingested, 2 out of scope, five two-turn
  chats among them). Scoring is counting only: no judge model, no AWS cost. Whether Search uses the earlier
  query of a chat at all is not known; the follow-up cases are there to show it.

  ```bash
  PQA_CHATBOT_MIN_INTERVAL=12 .venv/bin/python capture_search.py \
      --cases "../../qa/golden/assistant/meity-search-v1/search_trial_40.json" --out data/artifacts/search_trial_captured.json
  .venv/bin/python tools/score_search.py data/artifacts/search_trial_captured.json
  ```
- **The developer's Word-download, upload and screen changes** (items 6 to 10 of the note). They are not chat
  turns; they belong to the portal test suite. Items 1 to 5 are covered by the developer-feature set below.
