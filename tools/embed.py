# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["fastembed>=0.4"]
# ///
"""Local text embedder for arpp's semantic search.

Protocol: a JSON list of strings on stdin -> a JSON list of vectors on stdout.
Runs a small ONNX model on CPU (no GPU, no PyTorch). The model (~70 MB) is downloaded
on first use and cached by fastembed. Invoked by arpp as `uv run --quiet tools/embed.py`,
which builds an isolated environment automatically.
"""
import json
import os
import sys

MODEL = os.environ.get("ARPP_EMBED_MODEL", "BAAI/bge-small-en-v1.5")


def main():
    texts = json.load(sys.stdin)
    if not texts:
        print("[]")
        return
    from fastembed import TextEmbedding

    model = TextEmbedding(MODEL)
    print(json.dumps([[round(float(x), 5) for x in v] for v in model.embed(texts)]))


if __name__ == "__main__":
    main()
