# AI Assistant evaluation: input format from a local build

We score the AI Assistant by asking it a fixed set of questions and judging what it returns. To score your local build, please run the questions below on it and send back what it returned, in the format described here. We then score it with the same pipeline we use for the portal, so the results compare directly.

You only send what the assistant returned. We keep the reference answers on our side, so the test stays blind.

## What to run

| File | What it holds | Mode |
|---|---|---|
| `questions_generate_reply.json` | 136 questions (87 `main`, 49 `developer_changes`), 31 of them follow-ups | Generate reply |
| `questions_search.json` | 40 queries, 5 of them follow-ups | Search |

**Rules**

1. **One new chat per question.** A question with `follow_up_of` is the exception: ask it in the same chat, straight after the question it names. For Generate reply, put the earlier turns in `messages` the way the frontend does: `[user Q1, assistant A1, user Q2]`.
2. **Send the question text exactly as given**, line breaks included. Don't edit, trim or translate it.
3. **Generate reply** is `POST /chat/stream` with `"type": "generate"`, as the portal sends it. **Search** is `POST /search` with the given `max_results`.
4. **Use the same knowledge base as the portal:** the 2,250 ingested documents, with **Rajya Sabha session 271 left out**. 35 of the questions test how the assistant behaves without that session, so if it is ingested, those results mean nothing.
5. **Every id once.** If a question fails, still send its row, with an empty answer and the error.
6. **Don't edit the output.** Send the answer and the sources exactly as your API returns them.

## What to send back

Two JSON files, UTF-8.

### `local_generate_reply.json`

```json
{
  "assistant_build": "git commit or version of the build you ran",
  "model": "LLM model id the build used",
  "captured_at": "2026-11-27T11:00:00+05:30",
  "answers": [
    {
      "id": "GD-MTY-LS17-2-U2536-V",
      "answer": "ANSWER\n(SHRI RAVI SHANKAR PRASAD)\n\n(a) to (c): There is no proposal with the Ministry ...",
      "streamed_text": "ANSWER (SHRI RAVI SHANKAR PRASAD) (a) to (c): There is no proposal ...",
      "sources": [
        {
          "filename": "lok_sabha/lok_sabha_17/Session_II/AU2536.md",
          "full_text": "[Ministry: Ministry of Electronics and Information Technology] [House: lok_sabha] ... the whole chunk",
          "assembly": "lok_sabha",
          "session_date": "2019-12-04",
          "question_number": "2536",
          "question_type": "Unstarred",
          "topic": "SOCIAL MEDIA MONITORING HUB",
          "score": 0.848,
          "result_type": "kb"
        }
      ],
      "seconds": 13.7,
      "error": null
    }
  ]
}
```

| Field | Required | What it is |
|---|---|---|
| `id` | yes | The question's id from `questions_generate_reply.json` |
| `answer` | yes | The final answer, from the `complete` event's `answer`. `""` if it failed. |
| `sources` | yes | The `complete` event's `sources`, in order, every field kept. Each must carry the fields below. |
| `sources[].full_text` | yes | The **whole** chunk text given to the model, not the preview. Faithfulness and retrieval are scored against it. |
| `sources[].filename`, `assembly`, `session_date`, `question_number`, `question_type` | yes | Identify the document, so we can check the right reply was used |
| `sources[].result_type` | yes | `kb` for a knowledge-base document, `mcp` for a tool result. An `mcp` source has an empty `filename`; keep it anyway. |
| `sources[].topic`, `score` | if available | Shown in the report |
| `streamed_text` | if available | All `token` events joined. We check it matches `answer`. |
| `seconds` | if available | Time from sending the question to the `complete` event |
| `error` | yes | `null`, or what went wrong (HTTP status, timeout, stream cut off) |

### `local_search.json`

For the comparison of the current hybrid search with a new approach, use `SEARCH_COMPARISON.md` instead.

```json
{
  "assistant_build": "git commit or version of the build you ran",
  "captured_at": "2026-11-27T11:00:00+05:30",
  "results": [
    {
      "id": "SR-ING-SUBJ-02",
      "documents": [
        {
          "rank": 1,
          "filename": "lok_sabha/lok_sabha_18/Session_VII/AU5493_VaI9Fe.md",
          "score": 0.822,
          "house": "lok_sabha",
          "question_number": "5493",
          "question_type": "Unstarred",
          "session_date": "2026-03-25",
          "topic": "ROLE OF DRONE TECHNOLOGY IN CREATING NEW EMPLOYMENT OPPORTUNITIES",
          "text_preview": "[Ministry: Ministry of Electronics and Information Technology] ..."
        }
      ],
      "seconds": 4.5,
      "error": null
    }
  ]
}
```

| Field | Required | What it is |
|---|---|---|
| `id` | yes | The query's id from `questions_search.json` |
| `documents` | yes | What `/search` returned, **in the order returned**, every field kept. `[]` if nothing came back. |
| `documents[].rank`, `filename`, `score`, `house`, `question_number`, `question_type`, `session_date` | yes | We score on which documents come back and where they rank |
| `documents[].topic`, `text_preview` | if available | Shown in the report |
| `seconds`, `error` | as above | |

## Before you send

- `answers` has 136 rows and `results` has 40, one per id.
- Every answered row has at least one source with a non-empty `full_text`.
- Follow-ups were asked in the same chat as the question they follow.
