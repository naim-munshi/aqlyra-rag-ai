# Model capacity ablation — development only
The exact-head 66241b9 run 49004068964 demonstrated all 9 expected-document sets
packed, no exact answers in either 256-token nonthinking arm, and only 2/9
exact answers with thinking. Compact prompt cut mean latency from 3.32s to 1.97s
without improving answer accuracy. Medium thinking failed the required-refusal
gate (2/3 vs 3/3); do not promote.

Next diagnostic: Qwen3-0.6B vs Qwen3-1.7B, pinned revisions, BF16 CPU on both,
same embedding model, same 12 development smoke cases, same retrieval/packing,
same 256-token cap, two nonthinking prompts. No provider API. Both models use
identical dtype and corrected chat-template tokenization (no duplicate special
tokens). Compare the new small control rather than historical FP32 latency.
Independent runners may differ in hardware; latency comparisons are exploratory.
48 generations maximum across two jobs, 45-minute timeout per job; each artifact
separate. Any incomplete run is inconclusive. No quality claim before results.
The larger model is an experimental capacity candidate, not a deployment choice;
memory and performance on Render are not assumed. Required refusal and forbidden
fragment gates remain mandatory. No tuning or promotion on this reused smoke.
Pinned source: https://huggingface.co/Qwen/Qwen3-1.7B/tree/0fa42c2d7d84b04fafae145d7c0263b77225bbc8
