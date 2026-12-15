# Search comparison: current hybrid search against a new approach

We want to compare two ways of retrieving documents for the AI Assistant's Search mode on the same 40 queries
(`questions_search.json` in this folder). Please run **both** on your local setup, the current hybrid search and
the new approach, and send us both outputs. We keep the expected documents on our side, so the test stays blind.

We ask for both from you, rather than using our portal capture for the hybrid side, so that the two differ only
in the approach: same index, same machine, no score cut-off.

## Run both the same way

1. **Same documents.** Both approaches search the 2,250 ingested documents, with **Rajya Sabha session 271 left
   out**: 10 of the queries check that a reply from that session never comes back. If the new approach needs its
   own index or its own chunking, build it from the same documents and say how it differs.
2. **Top 10 for every query, no score cut-off.** Send `max_results: 10` and turn off the minimum score, so a query
   returns 10 documents wherever 10 exist. The portal cuts results by score today (it returned between 0 and 10).
   Tell us the cut-off each approach would use in production, and we apply it ourselves.
3. **One result per document**, the way `/search` does now: each document once, at the rank of its best chunk, with
   that chunk's `chunk_index`. If the new approach ranks chunks, merge them into documents the same way.
4. **Send the query text exactly as given**, Hindi, Hinglish and typos included.
5. **Follow-ups.** The 5 queries with `follow_up_of` are sent straight after the query they name, with the same
   `session_id`, as the portal does for a second search in the same chat. If an approach ignores the session, say so.
6. **Every id once.** If a query fails, keep its row with the error.
7. **Don't edit the output.**

## What to send

Two files, one per approach: `search_hybrid.json` and `search_<new approach>.json`, in the same shape:

```json
{
  "approach": {
    "name": "hybrid (current)",
    "how_it_retrieves": "for example: BM25 and dense vectors, fused by ..., weights ...",
    "embedding_model": "...",
    "reranker": "model name, or none",
    "chunking": "how documents are split: size, overlap, tables",
    "score_cutoff_in_production": 0.08,
    "index": {"documents": 2250, "rajya_sabha_271_left_out": true, "built_at": "..."},
    "build": "git commit",
    "hardware": "machine the queries ran on"
  },
  "captured_at": "2026-12-02T11:00:00+05:30",
  "results": [
    {
      "id": "SR-ING-SUBJ-02",
      "session_id": "4a8cf75a-9bcd-4a53-8a96-5c3511c43637",
      "seconds": 2.42,
      "error": null,
      "reply": {
        "query": "role of drone technology in creating new employment opportunities",
        "total": 10,
        "embeddingModel": "...",
        "documents": [
          {
            "id": "5493",
            "score": 0.822,
            "year": 2026,
            "text": "[Ministry: Ministry of Electronics and Information Technology] [House: lok_sabha] ... the whole chunk",
            "summary": "...",
            "metadata": {
              "filename": "lok_sabha/lok_sabha_18/Session_VII/AU5493_VaI9Fe.md",
              "house": "lok_sabha",
              "question_number": "5493",
              "question_type": "Unstarred",
              "session_date": "2026-03-25",
              "topic": "ROLE OF DRONE TECHNOLOGY IN CREATING NEW EMPLOYMENT OPPORTUNITIES",
              "chunk_index": 0,
              "chunk_count": 5,
              "chunk_type": "qa_text"
            }
          }
        ]
      }
    }
  ]
}
```

`reply` is the JSON that `POST /search` returns, unchanged, with `documents` in rank order. If the new approach
does not sit behind `/search`, give its results the same fields and nesting.

| Field | Required | Why |
|---|---|---|
| `metadata.house`, `question_number`, `question_type`, `session_date`, `filename` | yes | We match each result to the expected reply on house, question number and date, and on file name when those are missing |
| `score` | yes | The final score the ranking used. Say in `approach` what scale it is on |
| `text` | yes | The **whole** chunk that matched, not a preview. We use it to judge whether a result is relevant |
| `metadata.chunk_index`, `chunk_count`, `chunk_type` | yes | Which part of the document matched |
| `id`, `summary`, `metadata.topic` | if available | Shown in the report |
| `seconds` | yes | From sending the query to the reply arriving, on the same machine for both approaches |
| `error` | yes | `null`, or what went wrong |

## Before you send

- Each file has 40 rows, with the same 40 ids as `questions_search.json`.
- Each answered row has 10 documents, unless fewer than 10 match at all.
- Each follow-up has the `session_id` of the query it follows.

## How it will be scored

At document level, at 1, 3, 5 and 10 results: hit rate, recall, precision, mean reciprocal rank and nDCG, on the
25 queries whose reply is ingested. The 3 follow-ups on an ingested reply are scored separately. The 10 queries whose
reply is left out and the 2 out-of-scope queries have no right answer in the index: for those we count what is
returned that should not be. Response time is reported for both.
