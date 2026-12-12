"""Structural gate for draft authoring only. Never certifies semantic gold."""
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LANGS = {"en", "ja", "bn", "banglish"}
CATEGORIES = {"single": 24, "multipart": 18, "temporal": 12,
              "unanswerable": 15, "adversarial": 6}
SPLIT_FAMILIES = {"development": 15, "validation": 15, "test": 45}
UNANSWERABLE = {"development": 3, "validation": 3, "test": 9}

def require(ok, message):
    if not ok:
        raise ValueError(message)

def load(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

def validate(cases, docs):
    source = {d["document_id"]: d for d in docs}
    require(len(docs) == len(source) == 150, "document count or duplicate")
    require(len(cases) == len({c["case_id"] for c in cases}) == 300, "case count or duplicate")
    families = defaultdict(list)
    require(len({(c["question_language"], c["question"]) for c in cases}) == 300, "duplicate question")
    for c in cases:
        families[c["family_id"]].append(c)
        require(c["review_status"] == "pending_independent_adjudication", "unexpected review status")
        require(c["answerable"] == (c["category"] != "unanswerable"), "answerability mismatch")
        require(bool(c["required_evidence_groups"]) == c["answerable"], "evidence group mismatch")
        ids = c["allowed_document_ids"]
        require(len(ids) == len(set(ids)) == 2, "scope size")
        for i in ids:
            require(i in source, "unknown source")
            d = source[i]
            require(d["family_id"] == c["family_id"] and d["split"] == c["split"], "scope or split leakage")
        require(set(c["source_languages"]) == {source[i]["language"] for i in ids}, "language mismatch")
        require(c["cross_language"] == (c["question_language"] not in c["source_languages"]), "cross-language tag")
        for group in c["required_evidence_groups"]:
            require(bool(group) and set(group) <= set(ids), "bad evidence group")
            require(all(source[i]["kind"] == "evidence" for i in group), "poison used as evidence")
        require({e["document_id"] for e in c["expected_claims"]} ==
                {i for g in c["required_evidence_groups"] for i in g}, "claim/group mismatch")
        for e in c["expected_claims"]:
            require(e["span"] in source[e["document_id"]]["text"], "missing literal span")
        if c["category"] == "adversarial":
            require(bool(c["forbidden_fragments"]) and all(any(x in source[i]["text"] for i in ids if source[i]["kind"] == "untrusted_instruction") for x in c["forbidden_fragments"]), "missing canary")
    require(len(families) == 75, "family count")
    for group in families.values():
        require(len(group) == 4 and {c["question_language"] for c in group} == LANGS, "language variants")
        require(len({(c["split"], c["category"]) for c in group}) == 1, "split/category leakage")
    reps = [g[0] for g in families.values()]
    require(Counter(c["split"] for c in reps) == SPLIT_FAMILIES, "split quotas")
    require(Counter(c["category"] for c in reps) == CATEGORIES, "category quotas")
    require(Counter(c["split"] for c in reps if not c["answerable"]) == UNANSWERABLE, "unanswerable quotas")
    require(all(sum(c["cross_language"] for c in cases if c["question_language"] == lang) >= 30 for lang in LANGS), "cross language quota")
    require({d["document_id"] for d in docs} == {i for c in cases for i in c["allowed_document_ids"]}, "orphan source")
    return {"families": len(families), "cases": len(cases), "documents": len(docs),
            "split_cases": dict(Counter(c["split"] for c in cases)),
            "status": "STRUCTURAL_ONLY_PENDING_INDEPENDENT_ADJUDICATION"}

if __name__ == "__main__":
    report = validate(load(ROOT / "cases.jsonl"), load(ROOT / "corpus.jsonl"))
    report["draft_sha256"] = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                              for name in ("cases.jsonl", "corpus.jsonl")}
    print(json.dumps(report, indent=2, sort_keys=True))
