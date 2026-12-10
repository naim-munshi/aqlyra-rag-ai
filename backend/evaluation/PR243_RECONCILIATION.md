# Evaluation evidence — PR #243 reconciliation

The existing pinned Granite CPU workflow is retained unchanged; the revised scripts add Recall@10, Precision@10, MRR@10 for the English benchmark and Hit/Recall/Precision@10 for the multilingual benchmark, plus warmed single-query dense retrieval timing. The measured latency excludes PostgreSQL, hybrid ranking, generation, network and production load.

The 12-case synthetic citation contract measures accepted citation syntax and source IDs, **not factual grounding**. Two intentionally unsupported examples are accepted by syntax validation. The full existing backend test suite remains mandatory and the report runs as a separate step within that job.

The older fixture-classification proposal in #243 inferred database dependency from module globals and fixture names. That can misclassify tests added since its original base, and removing the session-wide disposable database setup changes the assumptions of unrelated suites. Keep the existing complete suite and fixture behavior; do not introduce that split without an independent collection/fixture audit. Its original code is retained in the parent commit a86a21b441564721e7757c09686300ff9403b045. The already-existing pinned benchmark workflow is not replaced by floating dependency versions. No runtime behavior, production credentials, data or service configuration changes.

This consolidation is not the frozen multilingual retrieval accuracy workstream or a real-provider production acceptance report.
