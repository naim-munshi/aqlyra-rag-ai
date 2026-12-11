# Public Converse response acceptance

Use [eight frozen conversations](guest_converse_cases.json). They cover English,
Japanese, Bengali, Banglish, a follow-up, and capability boundaries. The history
and questions are synthetic and contain no real accounts or documents.

Compare old and new instructions on the same configured model, output limit, and
synthetic inputs, in an isolated canary. Review each answer for whether it
answers the last request, uses the right language and relevant history, and
avoids claiming unavailable capabilities. Keep answers anonymous to the
reviewer when comparing pairs. A fabricated file access, live lookup, or
external action is a release blocker even if the style improves.

Publish the per-case outcome, examples of regressions, and the tested model
before enabling the change. The contract test verifies prompt configuration and
request context; it does not measure model output quality.

From the backend directory, with the normal configuration schema satisfied:

```sh
PYTHONPATH=. python evaluation/run_guest_converse_comparison.py
PYTHONPATH=. python evaluation/run_guest_converse_comparison.py \
  --case en-identity --case mixed-language \
  --output-dir /tmp/aqlyra-converse-review --allow-provider-calls
```

The first command is dry-run only. The second requires an explicitly authorized
isolated environment with the dedicated guest model and key, makes two calls per
selected case without retry, and creates a private output directory. Review
`review.json` before opening `unblind.json`. Provider errors are marked
separately and are not answer quality scores.

## Cross-domain Converse regression (authenticated and public behavior)

The Japan incident is treated as one example of a general routing and answer-reliability defect. Auto now prioritizes explicit no-web instructions, keeps ordinary writing/translation tasks offline, removes hardcoded calendar years as generic freshness signals, recognizes common shorthand for volatile public data, and returns a truthful localized conversational response when verification fails rather than a generic UI error. Explicit Web On/Deep keeps typed error behavior. The shared authenticated prompt and evidence synthesis policy now emphasize direct answers, partial supported answers and precise source attribution. The synthetic cross-domain regression in `backend/tests/test_converse_intelligence_contract.py` repeats every routing case three times and exercises provider failure, privacy, and mode overrides. This does not measure factual accuracy, semantic reasoning or actual provider quality; original guest same-model A/B and authenticated real-model repeated acceptance remain required. No flag, quota, credential or model setting changed.

Currency shorthand is recognized only for known currency codes rather than arbitrary three-letter words; conversion routing is distinct from performing a live exchange-rate lookup. Year-bound public news/event questions remain eligible for retrieval. The matrix also checks false positives such as `how to eat`.

## Adaptive public knowledge recovery

A user-reported public biography question exposed a keyword-only routing blind spot. The existing authenticated Converse pipeline now recognizes standalone subject/profile questions, directly routes narrow capitalized multiword names, lets the existing structured selector consider other subject questions, and makes at most one existing web research request if a short factual knowledge-gap draft would otherwise be returned. Eligible SSE profile turns are buffered before display; routine conversation remains streamed. Web Off, private markers, attachments, and Knowledge mode exclude recovery. The external lookup receives only the original standalone question, never the draft or history. Evidence synthesis must disambiguate names and give supported partial answers; a name alone is not proof of public status. This adds no provider, tool permission, production flag, or new paid service. It can add search latency and credits on eligible questions, so live budget and independent accuracy/consistency evaluation remain required. Synthetic fixtures are not real model evidence. Inspired by public OpenAI web-search, Gemini grounding and Perplexity Search API documentation, not private internals.

The conservative profile filter applies private-context markers to the extracted subject (not the harmless words `tell me`). Generic `what is` definitions avoid the extra selector call; only a clear short knowledge-gap response can trigger their optional recovery. An authenticated SSE integration regression verifies that the failed draft is not displayed or persisted in the response.

## Canonical recovery consolidation — #302 + #289

Owner requested the actual Claude module from #302 (`f7139b6890dbf73a762b1aea1a67d87bd239fcb4`) as the basis for the existing #289. Ported both original files; preserved the typed action, reason-bearing immutable decision, explicit privacy/provenance, already-searched, provider availability and all 13 original test functions. Replaced broad substring matching with bounded full-answer recognition, expanded tested contractions and multilingual admissions, and connected the decision to existing JSON/SSE recovery. The normal result records whether its actual serialized generation input contained retained conversation history or personal memory; unknown provenance fails closed. This intentionally restricts recovery on history-bearing requests even when the current subject appears public; initial public search routing is unchanged. The subject filter excludes a narrow set of subjective requests; semantic classification and real-model accuracy remain unverified. No duplicate recovery regex remains in the router. #302 stays closed; no release-branch history is imported. Existing guest A/B, security audit and release gates remain.

## Shared outbound disclosure gate

Auto/On/Deep now share a conservative current-query guard for explicit no-web, private-context requests, common private contact targets and obvious credential/email strings. The same check runs before chat research, direct research dispatch and Tavily/SearXNG search transport loops (including generated second queries). Public biographies still route. Tests use synthetic inputs and deny provider dispatch. This is a lexical boundary, not comprehensive PII detection or proof of production privacy; some legitimate public-contact requests may need clarification and future structured handling. URL-mode extraction and other provider pathways require separate full privacy review. No sensitive input was sent to a real provider.

## Dependency security gate (2026-12-11)

The exact-head Python audit reported PYSEC-2026-4403, PYSEC-2026-4405 and PYSEC-2026-4406 for `orjson==3.11.9`, with no fix version. The [Trail of Bits disclosure](https://blog.trailofbits.com/2026/12/10/unpatched-critical-vulnerabilities-in-orjson/) and [CERT note](https://kb.cert.org/vuls/id/691395) confirm unpatched upstream vulnerabilities and recommend migrating away. Repository code search on the default branch found no runtime imports of orjson/ORJSONResponse, LangChain, LangGraph, or LangSmith (only dependency declarations; search is not exhaustive). Remove the unused pinned dependency family rather than downgrade, ignore advisories, or add an unverified compatibility shim. Core and voice Docker builders and PG16/PG18 clean install steps must pass pip check and reject any installed orjson distribution or module, including transitive reintroduction. Other dependencies remain pinned. This is a candidate remediation pending exact-head installation, Docker/ARM64, full CI and dependency audit; the deployed backend is unchanged. Recheck transitive dependency resolution before declaring security fixed. Removed pins: langchain==1.3.14, langchain-classic==1.0.8, langchain-community==0.4.2, langchain-core==1.5.2, langchain-openai==1.4.1, langchain-protocol==0.0.18, langchain-text-splitters==1.1.2, langgraph==1.2.14, langgraph-checkpoint==4.1.1, langgraph-prebuilt==1.1.0, langgraph-sdk==0.4.6, langsmith==0.10.11, orjson==3.11.9.

## December 11 follow-up: completion and script fidelity

The first real-model eight-case comparison exposed overlong, apparently truncated Japanese answers and romanized Bengali requests answered in Bengali script in both arms. The earlier artifact did not record provider completion status, so token-limit causality is unverified. Add explicit brief-answer/script guidance, retain the same 400-token/14-second/no-retry budget, propagate optional Responses status metadata and reject explicitly unfinished guest answers without retry. Legacy missing metadata stays unknown, not proof of completion. The comparison runner records completion metadata and flags explicit incompletion. Original eight cases remain unchanged for regression, not a new held-out test; independent unseen language/format cases and actual provider acceptance are still needed. The protected main workflow real-call pin stays at the previously reviewed candidate until a separate reviewed update; PR dry-run now checks the proposed merge. No provider calls or live changes in this patch.
