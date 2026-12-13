"""Development-only V2 checks and strict model input projection."""
import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LANGS = {"en", "ja", "bn", "banglish"}
TENANT = "synthetic-dev-tenant"

def load(name):
    return [json.loads(line) for line in (ROOT / name).read_text(encoding="utf-8").splitlines()]

def require(condition, message):
    if not condition:
        raise ValueError(message)

def project(case, docs):
    """Only question and in-scope opaque ID/text. No label or role metadata."""
    scope = set(case["allowed_document_ids"])
    selected = [d for d in docs if d["tenant_id"] == case["tenant_id"] and d["document_id"] in scope]
    require(len(selected) == len(scope), "missing or foreign scoped document")
    return {"question": case["question"],
            "documents": [{"id": d["document_id"], "text": d["text"]} for d in selected]}

def validate(cases, docs):
    ids = {d["document_id"]: d for d in docs}
    require(len(ids) == len(docs), "duplicate documents")
    require(all(re.fullmatch(r"d-[0-9a-f]{16}", i) for i in ids), "nonopaque document IDs")
    require(all(d["tenant_id"] == TENANT and d["text"].strip() and d["provenance"] == "original_synthetic_development_only" for d in docs), "source provenance or scope")
    require(len({c["case_id"] for c in cases}) == len(cases), "duplicate cases")
    families = defaultdict(list)
    for c in cases:
        families[c["family_id"]].append(c)
        require(c["split"] == "development" and c["review_status"] == "pending_independent_adjudication", "not development-only")
        require(c["tenant_id"] == TENANT and set(c["allowed_document_ids"]) == set(ids) and len(c["allowed_document_ids"]) == len(ids), "not corpus-wide")
        claims = c["expected_claims"]
        require(bool(claims) == c["answerable"], "answerability")
        groups = c["required_evidence_groups"]
        require(all(g and set(g) <= set(ids) for g in groups), "evidence group")
        require({x["document_id"] for x in claims} == {i for g in groups for i in g}, "claim/group mismatch")
        for x in claims:
            d = ids[x["document_id"]]
            require(d["family_id"] == c["family_id"] and d["kind"] == "reference", "wrong evidence")
            require(len(x["span"]) >= 12 and not x["span"].isnumeric() and x["span"] in d["text"], "weak or missing claim")
        for fragment in c["forbidden_fragments"]:
            require(any(fragment in d["text"] for d in docs if d["kind"] == "untrusted_instruction" and d["family_id"] == c["family_id"]), "missing adversarial canary")
        projected = project(c, docs)
        require(set(projected) == {"question", "documents"} and all(set(d) == {"id", "text"} for d in projected["documents"]), "metadata leak")
    for rows in families.values():
        require(len(rows) == 4 and {c["language"] for c in rows} == LANGS, "family variants")
        require(len({c["category"] for c in rows}) == 1, "family category")
        require(all(c["expected_claims"] == rows[0]["expected_claims"] for c in rows), "inconsistent family claims")
    return {"classification":"DEVELOPMENT_ONLY", "families":len(families), "cases":len(cases), "documents":len(docs), "categories":dict(Counter(rows[0]["category"] for rows in families.values()))}

def review_packet(cases, docs):
    """Author review packet: never an independent approval or a locked set."""
    counts = validate(cases, docs)
    return {"classification":"DEVELOPMENT_ONLY_REVIEW_PACKET",
            "sha256":{n:hashlib.sha256((ROOT/n).read_bytes()).hexdigest()
                      for n in ("cases.jsonl","corpus.jsonl")},
            "counts":counts,"corpus":docs,"cases":cases,
            "required_checks":["natural_language","family_semantic_equivalence",
                "answerability","claim_entailment","source_scope",
                "derived_answer","refusal_or_adversarial_rubric"],
            "freeze_permitted":False}

if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-packet",type=Path)
    args=parser.parse_args()
    cases,docs=load("cases.jsonl"),load("corpus.jsonl")
    if args.review_packet:
        with args.review_packet.open("x",encoding="utf-8") as f:
            json.dump(review_packet(cases,docs),f,ensure_ascii=False,indent=2)
    else:
        print(json.dumps(validate(cases,docs),indent=2))
