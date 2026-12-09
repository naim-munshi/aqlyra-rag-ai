"""Generate a reproducible offline translation fixture for the public JA benchmark."""
import argparse
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import onnxruntime as ort
import sentencepiece as spm

MODEL = "onnx-community/opus-mt-ja-en"
REVISION = "05470cd69b62aa32e3ee64ccfd41279789ee4b1e"
FILE_NAMES = (
    "config.json", "source.spm", "target.spm", "vocab.json",
    "onnx/encoder_model_quantized.onnx", "onnx/decoder_model_quantized.onnx",
)


def make_translator(root):
    cfg = json.loads((root / "config.json").read_text())
    vocab = json.loads((root / "vocab.json").read_text())
    pieces = {v: k for k, v in vocab.items()}
    source = spm.SentencePieceProcessor(model_file=str(root / "source.spm"))
    target = spm.SentencePieceProcessor(model_file=str(root / "target.spm"))
    eos, start = cfg["eos_token_id"], cfg["decoder_start_token_id"]
    so = ort.SessionOptions()
    so.intra_op_num_threads = so.inter_op_num_threads = 1
    so.enable_cpu_mem_arena = False
    so.enable_mem_pattern = False
    encoder, decoder = [
        ort.InferenceSession(str(root / name), sess_options=so, providers=["CPUExecutionProvider"])
        for name in FILE_NAMES[-2:]
    ]

    def translate(text):
        tokens = source.encode(text, out_type=str)
        if not 1 <= len(tokens) <= 128:
            raise ValueError("Benchmark question exceeds supported token bounds")
        ids = np.array([[vocab.get(piece, vocab["<unk>"]) for piece in tokens] + [eos]], dtype=np.int64)
        mask = np.ones_like(ids)
        hidden = encoder.run(["last_hidden_state"], {"input_ids": ids, "attention_mask": mask})[0]
        output = [start]
        for _ in range(64):
            logits = decoder.run(["logits"], {
                "input_ids": np.array([output], dtype=np.int64),
                "encoder_attention_mask": mask,
                "encoder_hidden_states": hidden,
            })[0][0, -1].copy()
            logits[start] = -np.inf
            token = int(logits.argmax())
            if token == eos:
                translated = target.decode([pieces[t] for t in output[1:]]).strip()
                if translated:
                    return translated
                break
            output.append(token)
        raise ValueError("Decoder returned an empty or unbounded translation")

    return translate


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--weights", required=True, type=Path)
    p.add_argument("--queries", default=Path("backend/evaluation/retrieval_cases_cross_language.json"), type=Path)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    rows = json.loads(args.queries.read_text())["translations"]
    translate = make_translator(args.weights)
    # Warm up the runtime before recording per-query execution time.
    translate("これは翻訳のテストです。")
    fixture = []
    for row in rows:
        start = perf_counter()
        english = translate(row["ja"])
        fixture.append({"query_id": row["query_id"], "english": english,
                        "ms": round(1_000 * (perf_counter() - start), 2)})
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({
        "model": MODEL, "revision": REVISION, "decode": "greedy, max 64 output tokens",
        "results": fixture,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Translated {len(fixture)} public synthetic queries.")


if __name__ == "__main__":
    main()
