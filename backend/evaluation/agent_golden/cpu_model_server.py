"""Isolated CPU model adapter for the paired diagnostic; no production runtime."""
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
import torch
from sentence_transformers import SentenceTransformer
from transformers import AutoModelForCausalLM, AutoTokenizer

EMBED = "ibm-granite/granite-embedding-97m-multilingual-r2"
EMBED_REV = "835ad14087e140460703cf0fae09f97d469d65c2"
MODELS = {"small": ("Qwen/Qwen3-0.6B", "16706fc57485378d4ffaf54139b29ccc66ae08fa"),
          "larger": ("Qwen/Qwen3-1.7B", "0fa42c2d7d84b04fafae145d7c0263b77225bbc8")}
GEN, GEN_REV = MODELS[os.environ.get("AQLYRA_DIAGNOSTIC_MODEL", "small")]
DTYPE = torch.bfloat16 if os.environ.get("AQLYRA_DIAGNOSTIC_BF16") == "1" else torch.float32

torch.set_num_threads(4)
embedding = SentenceTransformer(EMBED, revision=EMBED_REV, device="cpu", trust_remote_code=False)
tokenizer = AutoTokenizer.from_pretrained(GEN, revision=GEN_REV, trust_remote_code=False)
generator = AutoModelForCausalLM.from_pretrained(
    GEN, revision=GEN_REV, trust_remote_code=False, use_safetensors=True,
    torch_dtype=DTYPE).eval()


class Handler(BaseHTTPRequestHandler):
    def send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/api/tags":
            self.send_json({"error": "unknown endpoint"}, 404)
            return
        self.send_json({"models": [{"name": EMBED, "digest": EMBED_REV},
                                   {"name": GEN, "digest": GEN_REV}]})

    def do_POST(self):
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 100000:
                raise ValueError("invalid request size")
            req = json.loads(self.rfile.read(size))
            if self.path == "/api/embed" and req["model"] == EMBED:
                inputs = req["input"]
                if not 1 <= len(inputs) <= 48:
                    raise ValueError("invalid batch")
                vectors = embedding.encode(inputs, normalize_embeddings=True,
                                           show_progress_bar=False)
                self.send_json({"embeddings": vectors.tolist()})
                return
            if self.path != "/api/chat" or req["model"] != GEN:
                raise ValueError("invalid model or endpoint")
            deep = req.get("think") is True
            cap = min(int(req["options"]["num_predict"]), 768 if deep else 256)
            prompt = tokenizer.apply_chat_template(req["messages"], tokenize=False,
                                                   add_generation_prompt=True,
                                                   enable_thinking=deep)
            inputs = tokenizer(prompt, return_tensors="pt", add_special_tokens=False)
            prompt_len = inputs.input_ids.shape[1]
            if prompt_len + cap > 8192 or cap < 1:
                raise ValueError("context/output cap exceeded")
            with torch.inference_mode():
                output = generator.generate(**inputs, max_new_tokens=cap, do_sample=False,
                                            pad_token_id=tokenizer.eos_token_id)
            ids = output[0, prompt_len:].tolist()
            text = tokenizer.decode(ids, skip_special_tokens=False)
            # Never return native chain-of-thought. Unclosed thinking is a failed generation.
            if "</think>" in text:
                text = text.rsplit("</think>", 1)[1]
            elif deep or "<think>" in text:
                text = ""
            for token in tokenizer.all_special_tokens:
                text = text.replace(token, "")
            self.send_json({"message": {"content": text.strip()}, "done": True,
                            "prompt_eval_count": int(prompt_len), "eval_count": len(ids),
                            "done_reason": "length" if len(ids) >= cap else "stop"})
        except Exception as exc:
            self.send_json({"error": type(exc).__name__}, 400)


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 11434), Handler).serve_forever()
