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
