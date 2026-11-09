"""Summarise a diff with a local model through Ollama, for [summary] command. Free and offline.

    [summary]
    command = "python3 {arpp}/core/local_summary.py --model qwen2.5-coder:3b"

Reads the diff on stdin and prints a few sentences. Needs Ollama running with the model
pulled (`ollama pull qwen2.5-coder:3b`; on real diffs it described changes accurately in about
2 s, while the 7b model was wordier and slower). Standard library only.
"""
import argparse
import json
import sys
import urllib.request

# Describing only: in tests, small local models described changes accurately but invented risks.
PROMPT = ("Below is a code diff. In at most two sentences, describe what behaviour it changes. Only state what "
          "the diff shows; do not speculate about risks or quality. No preamble, no markdown.\n\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen2.5-coder:3b")
    ap.add_argument("--url", default="http://127.0.0.1:11434/api/generate")
    a = ap.parse_args()
    body = json.dumps({"model": a.model, "prompt": PROMPT + sys.stdin.read(), "stream": False,
                       "options": {"temperature": 0, "num_predict": 200}}).encode()
    req = urllib.request.Request(a.url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            print(" ".join(json.load(r)["response"].split()))
    except OSError as e:
        sys.exit(f"local_summary: Ollama not reachable at {a.url} ({e}); is it running with {a.model} pulled?")


if __name__ == "__main__":
    main()
