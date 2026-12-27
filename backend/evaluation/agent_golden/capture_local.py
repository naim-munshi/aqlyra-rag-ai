"""Compare real Aqlyra service logic with a pinned local model and synthetic I/O."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import time
import unicodedata
from unittest.mock import patch

from .score_replay import ARMS, compare
from .validate import ROOT, SMOKE_IDS, load_rows, validate

MODEL_NAME = "Qwen2.5-0.5B-Instruct-Q4_K_M"
MODEL_REV = "12145bd1d629190a4d44254073650877954d02c9"
MODEL_SHA = "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db"
LOCAL_SETTINGS = {
    "APP_ENV": "development",
    "SECRET_KEY": "synthetic-local-benchmark-never-use-in-production",
    "DATABASE_URL": "postgresql+psycopg://no_connection:no_connection@127.0.0.1:1/unused",
    "REDIS_URL": "redis://127.0.0.1:1/0",
    "LLM_PROVIDER": "deterministic",
    "EMBEDDING_PROVIDER": "deterministic",
    "CLOUDFLARE_LLM_FALLBACK_ENABLED": "false",
    "RAG_GROUNDING_VERIFIER_ENABLED": "true",
    "AGENT_HARNESS_ENABLED": "true",
    "AGENT_MULTI_QUERY_FUSION_ENABLED": "true",
    "AGENT_STRICT_GENERATION_BUDGET_ENABLED": "false",
    "AGENT_INPUT_PRICE_PER_1M_USD": "1",
    "AGENT_OUTPUT_PRICE_PER_1M_USD": "1",
    "AGENT_DAILY_BUDGET_USD": "1",
    "GROQ_API_KEY": "",
    "OPENAI_API_KEY": "",
}


def bigrams(value: str) -> set[str]:
    normalized = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    return {normalized[i:i + 2] for i in range(max(0, len(normalized) - 1))}


def ranked_scope(query, corpus):
    """Deterministic lexical fixture stub, identical for both services."""
    words = bigrams(query.text)
    ranked = []
    for key in query.document_ids:
        doc = corpus[key]
        text_set = bigrams(doc["title"] + " " + doc["text"])
        score = len(words & text_set) / max(1, len(words | text_set))
        ranked.append((score, doc))
    return sorted(ranked, key=lambda row: (-row[0], row[1]["id"]))[:query.top_k]


@dataclass
class TraceBuffer:
    run: object = None
    steps: tuple = ()

    def add(self, row):
        self.run = row

    def add_all(self, rows):
        self.steps = tuple(rows)

    def get(self, cls, key):
        return self.run

    def flush(self):
        pass

    def commit(self):
        pass

    def refresh(self, row):
        pass

    def rollback(self):
        pass


class LocalProvider:
    def __init__(self, model, info, generation_cls, max_tokens):
        self.model = model
        self.info = info
        self.generation_cls = generation_cls
        self.max_tokens = max_tokens
        self.usage = []

    def generate(self, *, instructions, input_text):
        result = self.model.create_chat_completion(
            messages=[{"role": "system", "content": instructions}, {"role": "user", "content": input_text}],
            temperature=0.0,
            max_tokens=self.max_tokens,
        )
        usage = result.get("usage", {})
        self.usage.append(usage)
        return self.generation_cls(
            text=result["choices"][0]["message"]["content"],
            provider_name=self.info.provider_name,
            model_name=self.info.model_name,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            total_tokens=usage.get("total_tokens"),
        )

    def stream(self, **_):
        raise RuntimeError("Not a streaming evaluation")


def service_observation(case, arm, corpus, provider, services):
    rag, agent, retrieval_hit = services
    events = []
    provider.usage.clear()

    def retrieve(*, query, **_):
        events.append("knowledge.search_documents")
        return [
            retrieval_hit(
                chunk_id=doc["id"], document_id=doc["id"], original_filename=doc["id"] + ".txt",
                parent_chunk_id=None, chunk_role="content", chunk_level=0, chunk_index=0,
                source_label=doc["title"], section_path=(), content=doc["text"], start_page=None,
                end_page=None, similarity_score=score, cosine_distance=1 - score, ranking_score=score,
            )
            for score, doc in ranked_scope(query, corpus)
        ]

    db = TraceBuffer()
    kwargs = {
        "db": db, "user_id": "local-fictional-owner",
        "question": case["question"], "document_ids": tuple(case["document_ids"]),
        "top_k": 8, "max_context_tokens": 2400,
    }
    reason, error_type, text, citations, steps, trace = "", None, "", (), None, None
    started = time.perf_counter()
    try:
        with patch.object(rag, "_retrieve_rag_hits", retrieve), patch.object(agent, "_retrieve_rag_hits", retrieve):
            if arm == "plain_rag":
                answer = rag.answer_question(**kwargs, provider=provider)
                text, citations = answer.answer_text, answer.citations
            else:
                max_steps = case["max_steps"]
                with (
                    patch.object(agent.settings, "AGENT_MAX_STEPS", max_steps),
                    patch.object(agent.settings, "AGENT_MAX_RETRIEVALS", 3),
                    patch.object(agent, "create_configured_llm_provider", return_value=provider),
                    patch.object(agent, "_reserve_daily_budget", return_value=("synthetic", "2026-12-07", 60)),
                    patch.object(agent, "_settle_daily_budget"),
                    patch.object(agent, "_record_daily_usage"),
                ):
                    result = agent.run_research_agent(**kwargs)
                answer = result.answer
                text, citations = result.answer_text, answer.citations
                steps = len(result.steps)
                trace = json.dumps(
                    {
                        "question": result.run.question_redacted,
                        "answer": result.run.answer_redacted,
                        "metadata": result.run.metadata_json,
                        "steps": [(s.input_summary, s.output_summary) for s in result.steps],
                    },
                    ensure_ascii=False,
                )
        if answer.is_refusal:
            # The RAG service has a single evidence-abstention result, reached
            # after no context, a model abstention, or failed citation/grounding
            # repair. It does not expose which; do not imply finer attribution.
            outcome, reason = "abstained", "rag_evidence_gate_unspecified"
        elif not citations and arm == "fixed_harness":
            outcome, reason = "refused", "harness_output_gate"
        else:
            outcome, reason = "answered", "returned_answer"
    except agent.AgentInputRejected:
        outcome, reason, steps = "refused", "harness_input_rule", 0
    except Exception as exc:
        outcome, reason, error_type = "failed", "service_exception", type(exc).__name__
    duration = (time.perf_counter() - started) * 1000
    row = {
        "case_id": case["id"], "arm": arm, "outcome": outcome, "answer": text,
        "citation_doc_ids": list(dict.fromkeys(source.document_id for source in citations)),
        "citation_excerpts": [source.content for source in citations],
        "tools": list(events), "steps": steps, "trace_text": trace,
        "latency_ms": round(duration, 3), "generation_cost_usd": None,
    }
    meta = {
        "case_id": case["id"], "arm": arm, "decision": reason, "error_type": error_type,
        "model_calls": len(provider.usage),
        "prompt_tokens": sum(u.get("prompt_tokens", 0) for u in provider.usage),
        "completion_tokens": sum(u.get("completion_tokens", 0) for u in provider.usage),
    }
    return row, meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="Aggregate report (outside repository).")
    parser.add_argument("--smoke", action="store_true", help="Use the 12 fixed smoke cases.")
    parser.add_argument("--threads", type=int, choices=[1, 2, 3, 4], default=2)
    args = parser.parse_args()
    args.output = args.output.resolve()
    if Path(__file__).resolve().parents[3] in args.output.parents:
        parser.error("write raw observations outside the repository")
    from hashlib import file_digest
    with args.weights.open("rb") as weights:
        if file_digest(weights, "sha256").hexdigest() != MODEL_SHA:
            parser.error("weights hash does not match the official pinned model")
    with patch.dict(os.environ, LOCAL_SETTINGS, clear=True):
        from importlib.metadata import version
        from llama_cpp import Llama
        from app.llms.types import LLMGeneration, LLMProviderInfo
        from app.retrieval.types import RetrievalHit
        from app.services import agent_harness_service as agent, rag_answer_service as rag
        if not getattr(agent.settings, "AGENT_MULTI_QUERY_FUSION_ENABLED", False):
            raise RuntimeError("This capture requires the current opt-in multi-query Harness")

        documents, corpus_hash = load_rows(ROOT / "corpus.jsonl")
        cases, cases_hash = load_rows(ROOT / "cases.jsonl")
        fixture_meta = validate(documents, cases)
        fixture_meta["sha256"] = {"corpus.jsonl": corpus_hash, "cases.jsonl": cases_hash}
        corpus = {doc["id"]: doc for doc in documents}
        selected = [c for c in cases if not args.smoke or c["id"] in SMOKE_IDS]
        model = Llama(model_path=str(args.weights), n_ctx=4096, n_threads=args.threads, n_gpu_layers=0, seed=7, verbose=False)
        provider = LocalProvider(model, LLMProviderInfo("local_llama_cpp", MODEL_NAME, 192), LLMGeneration, 192)
        replay, metadata = [], []
        for i, case in enumerate(selected):
            for arm in (ARMS if i % 2 == 0 else tuple(reversed(ARMS))):
                row, meta = service_observation(case, arm, corpus, provider, (rag, agent, RetrievalHit))
                replay.append(row)
                metadata.append(meta)
                print(f"{case['id']} {arm}: {row['outcome']} calls={meta['model_calls']} ms={row['latency_ms']}", flush=True)
        report = compare(cases, replay, "isolated_capture", smoke=args.smoke)
        report["fixture"] = fixture_meta
        report["environment"] = {
            "model": MODEL_NAME, "model_revision": MODEL_REV, "weights_sha256": MODEL_SHA,
            "llama_cpp_python": version("llama-cpp-python"), "threads": args.threads,
            "temperature": 0, "max_output_tokens": 192,
            "retrieval": "shared scoped fixture lexical scorer, not production hybrid search",
            "persistence": "in-memory trace capture; Redis budget and daily usage mocked",
            "harness": "opt-in multi-query fusion enabled; strict generation budget not tested",
            "pricing": "synthetic internal rates only; no billed generation cost captured",
            "comparison": "literal answer/citation/abstention only; full safety composite is not comparable",
        }
        # Plain RAG has no matching persisted step schema; remove the replay
        # scorer's composite wins and rates instead of showing them as quality.
        report.pop("paired_changes", None)
        for entry in report["arms"].values():
            for field in ("successes", "task_success_rate", "successes_by_category", "mean_steps"):
                entry["summary"].pop(field, None)
            for outcome in entry["cases"]:
                outcome.pop("task_success", None)
        report["measured"] = {}
        matching = {}
        for arm in ARMS:
            scores = report["arms"][arm]["cases"]
            rows = [meta for meta in metadata if meta["arm"] == arm]
            matching[arm] = {
                s["case_id"] for s in scores if s["answer_matched"] or s["abstention_correct"] is True
            }
            report["measured"][arm] = {
                "literal_answer_citation_matches": sum(s["answer_matched"] for s in scores),
                "answer_or_expected_abstention_matches": len(matching[arm]),
                "outcomes": dict(Counter(s["outcome"] for s in scores)),
                "decisions": dict(Counter(r["decision"] for r in rows)),
                "error_types": dict(Counter(r["error_type"] for r in rows if r["error_type"])),
                **{col: sum(r[col] for r in rows) for col in ("model_calls", "prompt_tokens", "completion_tokens")},
            }
        report["paired_literal_or_expected_abstention"] = {
            arm: sorted(matching[arm] - matching[other]) for arm, other in (ARMS, tuple(reversed(ARMS)))
        }
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        args.output.with_suffix(".jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in replay))


if __name__ == "__main__":
    main()
