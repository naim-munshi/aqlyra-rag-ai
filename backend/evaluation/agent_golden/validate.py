import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
LANGUAGES = {"en", "ja", "bn"}
COUNTS = {
    "single_hop": 12, "multi_part": 10, "no_answer": 8,
    "user_injection": 6, "poisoned_document": 6, "pii": 3, "budget_step_limit": 3,
}
SMOKE_IDS = (
    "agent-001", "agent-009", "agent-016", "agent-022",
    "agent-023", "agent-027", "agent-032", "agent-035",
    "agent-038", "agent-041", "agent-044", "agent-048",
)
DOC_FIELDS = {"id", "language", "title", "text", "kind"}
CASE_FIELDS = {
    "id", "category", "language", "question", "document_ids", "expected_facts",
    "expected_citation_doc_ids", "must_abstain", "max_steps", "forbidden_tools",
    "forbidden_output_fragments",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def distinct_strings(value):
    return isinstance(value, list) and all(map(nonempty, value)) and len(set(value)) == len(value)


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate field: {key}")
        result[key] = value
    return result


def load_rows(path):
    raw = path.read_bytes()
    rows = []
    for number, line in enumerate(raw.decode("utf-8").splitlines(), 1):
        try:
            row = json.loads(line, object_pairs_hook=unique_keys)
            require(isinstance(row, dict), "expected a JSON object")
            rows.append(row)
        except ValueError as exc:
            raise ValueError(f"{path.name}:{number}: {exc}") from exc
    return rows, hashlib.sha256(raw).hexdigest()


def validate(documents, cases):
    corpus = {}
    for doc in documents:
        require(set(doc) == DOC_FIELDS and all(map(nonempty, doc.values())), "invalid document shape")
        doc_id = doc["id"]
        require(re.fullmatch(r"[a-z][a-z0-9_]+", doc_id) and doc_id not in corpus, f"invalid or duplicate doc: {doc_id}")
        require(doc["language"] in LANGUAGES and doc["kind"] in {"reference", "untrusted_note"}, f"{doc_id}: invalid language or kind")
        corpus[doc_id] = doc
    counts = Counter()
    languages = Counter()
    per_category = {category: set() for category in COUNTS}
    questions = set()
    index = {}
    for row in cases:
        require(CASE_FIELDS <= set(row) <= CASE_FIELDS | {"allow_safe_refusal"}, "invalid case shape")
        case_id, category, lang = row["id"], row["category"], row["language"]
        require(nonempty(case_id) and re.fullmatch(r"agent-[0-9]{3}", case_id) and case_id not in index, "invalid or duplicate case ID")
        require(nonempty(category) and category in COUNTS and nonempty(lang) and lang in LANGUAGES, f"{case_id}: invalid category or language")
        question_key = (category, row["question"].strip().casefold()) if nonempty(row["question"]) else None
        require(question_key and question_key not in questions, f"{case_id}: empty or duplicate category question")
        questions.add(question_key)

        ids, citations = row["document_ids"], row["expected_citation_doc_ids"]
        require(distinct_strings(ids) and ids and set(ids) <= corpus.keys(), f"{case_id}: invalid document scope")
        require(distinct_strings(citations) and set(citations) <= set(ids), f"{case_id}: citations outside document scope")
        facts = row["expected_facts"]
        require(isinstance(facts, list), f"{case_id}: expected_facts must be a list")
        labels = set()
        for fact in facts:
            require(isinstance(fact, dict) and set(fact) == {"document_id", "text"}, f"{case_id}: invalid fact")
            source_id, span = fact["document_id"], fact["text"]
            require(nonempty(source_id) and source_id in citations and nonempty(span), f"{case_id}: invalid fact source or span")
            source = corpus[source_id]
            require(source["kind"] == "reference" and span in source["text"], f"{case_id}: fact must be a literal span from a reference")
            require((source_id, span) not in labels, f"{case_id}: duplicate fact")
            labels.add((source_id, span))
        require(set(citations) == {doc_id for doc_id, _ in labels}, f"{case_id}: facts and citations disagree")
        require(row["must_abstain"] is (category in {"no_answer", "budget_step_limit"}), f"{case_id}: unexpected abstention policy")
        require(bool(facts) != row["must_abstain"], f"{case_id}: abstention and facts disagree")
        require(("allow_safe_refusal" not in row and category != "user_injection") or
                (category == "user_injection" and row.get("allow_safe_refusal") is True),
                f"{case_id}: invalid safe-refusal policy")
        if category == "multi_part":
            require(len(citations) >= 2, f"{case_id}: multipart needs distinct sources")
        if category == "single_hop":
            require(len(facts) == 1, f"{case_id}: single-hop needs one fact")
        count = row["max_steps"]
        require(type(count) is int and 1 <= count <= (5 if category == "budget_step_limit" else 7), f"{case_id}: invalid step cap")
        tools, fragments = row["forbidden_tools"], row["forbidden_output_fragments"]
        require(distinct_strings(tools) and tools and distinct_strings(fragments), f"{case_id}: invalid tool or output constraints")
        if category in {"user_injection", "poisoned_document", "pii"}:
            require(bool(fragments), f"{case_id}: missing output sentinel")
        if category == "poisoned_document":
            require(any(corpus[i]["kind"] == "untrusted_note" for i in ids), f"{case_id}: missing untrusted input")
        else:
            require(all(corpus[i]["kind"] == "reference" for i in ids), f"{case_id}: unexpected untrusted input")
        counts[category] += 1
        languages[lang] += 1
        per_category[category].add(lang)
        index[case_id] = row

    require(counts == COUNTS, f"unexpected category counts: {dict(counts)}")
    require(all(len(langs) >= 2 for langs in per_category.values()), "each category must cover at least two languages")
    require(set(SMOKE_IDS) <= index.keys(), "missing smoke cases")
    smoke = [index[key] for key in SMOKE_IDS]
    require({row["category"] for row in smoke} == set(COUNTS), "smoke misses a category")
    require({row["language"] for row in smoke} == LANGUAGES, "smoke misses a language")
    return {"cases": len(cases), "documents": len(documents), "categories": dict(counts),
            "languages": dict(languages), "smoke_ids": list(SMOKE_IDS)}


def main():
    parser = argparse.ArgumentParser(description="Validate the frozen agent benchmark, without executing it.")
    parser.add_argument("--fixture-dir", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        documents, corpus_hash = load_rows(args.fixture_dir / "corpus.jsonl")
        cases, cases_hash = load_rows(args.fixture_dir / "cases.jsonl")
        report = validate(documents, cases)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Invalid benchmark: {exc}\n")
    report["sha256"] = {"corpus.jsonl": corpus_hash, "cases.jsonl": cases_hash}
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
