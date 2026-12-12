"""Prepare review packets and verify a proposed freeze, never self-approve.

Reviewer identities are externally attested; this code checks completeness,
not human independence or correctness. No provider, network or production data.
"""
import argparse
import hashlib
import json
from pathlib import Path
from evaluation.rag_phase0_candidate.validate import ROOT, load, validate

CHECKS = ("question_language", "semantic_equivalence", "answerability",
          "claim_entailment", "source_scope", "refusal_or_adversarial_rubric")

def hashes():
    return {n: hashlib.sha256((ROOT / n).read_bytes()).hexdigest()
            for n in ("cases.jsonl", "corpus.jsonl")}

def review_packet(cases, docs):
    validate(cases, docs)
    by_id = {d["document_id"]: d for d in docs}
    return {"classification": "candidate_review_only", "sha256": hashes(),
            "rows": [{"case_id": c["case_id"], "family_id": c["family_id"],
                      "language": c["question_language"], "question": c["question"],
                      "split": c["split"], "category": c["category"],
                      "evidence": [by_id[i] for i in c["allowed_document_ids"]],
                      "claims": c["expected_claims"], "answerable": c["answerable"],
                      "forbidden_fragments": c["forbidden_fragments"],
                      "required_checks": CHECKS} for c in cases]}

REJECTED_CASES_SHA = "d723b7cfe4f04382e31dd42c93d3ab6506abd400e05fbb468874fba05dad868d"
REJECTED_CORPUS_SHA = "2d743e02aeac75c9b23b3f361708d3001e3e7c41d6003eca01d04b1f7287fbc4"

def verify_review(cases, manifest, expected_hashes):
    if expected_hashes.get("cases.jsonl") == REJECTED_CASES_SHA or expected_hashes.get("corpus.jsonl") == REJECTED_CORPUS_SHA:
        raise ValueError("Rejected exposed V1 candidate cannot be frozen")
    if manifest.get("sha256") != expected_hashes:
        raise ValueError("review is not bound to current fixture bytes")
    expected = {c["case_id"] for c in cases}
    rows = manifest.get("rows", [])
    if len(rows) != len(expected) or {r["case_id"] for r in rows} != expected:
        raise ValueError("every case needs exactly one adjudicated review row")
    for row in rows:
        reviewers = row.get("reviewers", [])
        if len(reviewers) != 2 or len({r.get("reviewer_id") for r in reviewers}) != 2:
            raise ValueError("two distinct externally attested reviewers required")
        for reviewer in reviewers:
            if not isinstance(reviewer.get("reviewer_id"), str) or not reviewer["reviewer_id"].strip():
                raise ValueError("reviewer identity required")
            checks = reviewer.get("checks", {})
            if set(checks) != set(CHECKS) or any(v is not True for v in checks.values()):
                raise ValueError("all review checks must pass; revisions need fresh hashes")
        if row.get("adjudication") != "accepted":
            raise ValueError("unresolved case")
    if manifest.get("provenance_review") is not True or manifest.get("leakage_review") is not True:
        raise ValueError("dataset-level review incomplete")
    # This is a structural attestation gate, not a cryptographic identity check.
    return {"status": "REVIEW_MANIFEST_COMPLETE_OWNER_SIGNOFF_REQUIRED",
            "reviewed_cases": len(rows), "sha256": expected_hashes}

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--packet", type=Path)
    p.add_argument("--verify", type=Path)
    args = p.parse_args()
    if (args.packet is None) == (args.verify is None):
        p.error("choose exactly one of --packet or --verify")
    cases, docs = load(ROOT / "cases.jsonl"), load(ROOT / "corpus.jsonl")
    validate(cases, docs)
    if args.packet:
        with args.packet.open("x", encoding="utf-8") as f:
            json.dump(review_packet(cases, docs), f, ensure_ascii=False, indent=2)
    else:
        p.error("This repository fixture is exposed development data; final review must use an independently held external set")

if __name__ == "__main__":
    main()
