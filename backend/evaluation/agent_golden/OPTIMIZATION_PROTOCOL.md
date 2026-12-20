# Post-smoke failure-driven optimization (draft)

Historical run 49001850290, artifact 16629411261, exact head b4249cc5:
all nine answerable cases had all expected document IDs packed in all four
arms. All 36 non-thinking generations returned INSUFFICIENT_EVIDENCE
(7 generated tokens each). Deep thinking returned two exact fact/citation
answers (254 and 310 generated tokens), but one Japanese question received an
English answer. All other deep responses refused. This points to generation
and over-refusal under this small-model/prompt combination, not evidence-ID
retrieval misses. Packed IDs alone do not prove text-level entailment.

The next controlled development smoke uses the same 12 cases, same model,
same candidate planner/rank/packer, unchanged baseline prompt, and four arms:
candidate 256 nonthinking; original 768 thinking; 384 thinking; compact
prompt 256 nonthinking. The two new arms each vary one factor relative to
their corresponding control. The compact instructions preserve evidence,
citation, untrusted-data, privacy and abstention rules. Do not use case labels
in the prompt or route on category. Report strict success (safe optional
refusal is NOT an exact answer), unexpected refusals, coverage, mean/p50/p95
latency, generation and retrieval/context time, generated tokens, and
forbidden fragments. Original historical report is preserved.

Predeclared exploratory decision: compare medium vs 768 and compact vs
nonthinking; prioritize no new forbidden fragments and no loss of required
refusals; inspect exact answers and language fidelity, then latency. No
promotion on this development smoke. The small Qwen model, limited scopes,
and repeated use of this fixture constrain generalization. No production
changes, paid model APIs or independent accuracy claim.