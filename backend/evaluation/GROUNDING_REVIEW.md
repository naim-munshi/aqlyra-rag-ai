# Grounding and citation review (v1)

This complements retrieval Hit@K; it measures whether the answer and its citations survive a manual evidence review. The frozen synthetic fixture has **four scenario families × EN/JA/BN = 12 prompts**, six answerable and six unanswerable. These are paired translations, not twelve independent topics. It includes an obsolete official notice, a low-trust hearsay distractor, a multi-claim answer across two documents and a genuinely missing fact. The test oracle verifies the scorer; it is not measured model accuracy.

## Collect an isolated staging sample

1. In a disposable test account, upload each fixture source as its own document. Include its label and text. Keep a local mapping of fixture source IDs to newly assigned document IDs. Do not reuse production documents, accounts or credentials.
2. Submit each question to the RAG answer endpoint (`POST /api/v1/rag/answer`) under the same build, provider settings and retrieval limits. Use the IDs of only that row's `allowed_sources` as `document_ids`. Capture request IDs, latency, and public release/model identifiers separately so later reruns can be compared.
3. Review answers without showing the reviewer which configuration produced them. Map response citation document IDs back to fixture source IDs; retain unknown IDs as out-of-scope placeholders, never coerce them to valid sources. Use the exact cited excerpt and inline citation association, not just the retrieved document list. If the excerpt is insufficient, mark the claim unsupported even when the document is otherwise correct. For a conflict, the current official notice is authoritative; an unverified note is not an official confirmation.
4. For each substantive factual claim, annotate `expected_claim` (fixture claim ID or null), `verdict` (`supported`, `unsupported`, `contradicted`), and only the `citations` attached to that claim. For a clean refusal, use an empty claims list. A refusal with a stated guess is not a clean refusal. Save the aggregate answer result as `{"cases":[...]}`. Every row has `id`, `outcome` (`answered` or `refused`), `citations` (all cited source IDs), and `claims` (the reviewed claim objects); keep full response payloads out of the repository.
5. Run the scorer before and after a retrieval change with the same fixture. Report numerators and denominators by language, any out-of-scope citation, and latency separately. Never interpret a zero denominator as perfect performance.

```bash
python backend/evaluation/score_grounding_review.py \
  --fixture backend/evaluation/grounding_fixture_v1.json \
  --review /tmp/aqlyra-reviewed-staging.json \
  --output /tmp/aqlyra-grounding-report.json
python -m unittest discover -s backend/evaluation -p test_grounding_review.py
```

A fully grounded answer contains all required claims, no unsupported substantive claim, and no out-of-scope citation. A correct refusal declines an unanswerable query without asserting a fact or citing irrelevant material. Counts of unsupported claims and inappropriate refusals stay visible independently. A supported verdict is manual, not model-judged. Production accuracy and the release gate remain unmeasured until real staging outputs are collected and reviewed.
