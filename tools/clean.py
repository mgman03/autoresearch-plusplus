"""Rewrite agents' notes into plain, searchable prose with a small local language model.

Protocol (same as tools/embed.py): a JSON list of strings on stdin -> a JSON list of the
same length on stdout. Any text the model fails on comes back unchanged, so this can never
lose a note.

Backends:
    python3 tools/clean.py                                   # Ollama, qwen3.5:2b (default, local)
    python3 tools/clean.py --model gemma4:e2b                # any Ollama model
    python3 tools/clean.py --cmd "some-cli --print"          # any CLI reading a prompt on stdin
Ollama must be running (`ollama serve`) with the model pulled (`ollama pull qwen3.5:2b`).
Standard library only.
"""
import argparse
import json
import re
import shlex
import subprocess
import sys
import urllib.request

PROMPT = """You clean up research notes written by AI agents so that they can be searched.
Rewrite each note below as plain English: put spaces between run-together words, write
abbreviations out where they are obvious, keep every fact, number, name, identifier and
file path. Do not add, remove or interpret information. Keep it about as long as the note.

Answer with ONLY a JSON array of strings, one per note, in the same order.

Notes:
"""


def ask_ollama(model, prompt, host, timeout):
    body = json.dumps({"model": model, "prompt": prompt, "stream": False, "think": False,
                       "options": {"temperature": 0}}).encode()
    req = urllib.request.Request(f"{host}/api/generate", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)["response"]


def ask_cli(cmd, prompt, timeout):
    return subprocess.run(shlex.split(cmd), input=prompt, capture_output=True, text=True, timeout=timeout).stdout


def clean_batch(args, texts):
    prompt = PROMPT + json.dumps(texts, ensure_ascii=False, indent=0)
    try:
        answer = ask_cli(args.cmd, prompt, args.timeout) if args.cmd else \
            ask_ollama(args.model, prompt, args.host, args.timeout)
        m = re.search(r"\[.*\]", answer, re.S)
        out = json.loads(m.group(0)) if m else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        out = None
    if not isinstance(out, list) or len(out) != len(texts) or not all(isinstance(x, str) for x in out):
        return texts
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3.5:2b", help="Ollama model")
    ap.add_argument("--host", default="http://localhost:11434")
    ap.add_argument("--cmd", help="use this CLI (prompt on stdin) instead of Ollama")
    ap.add_argument("--batch", type=int, default=6)
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args()
    texts = json.load(sys.stdin)
    out = []
    for i in range(0, len(texts), args.batch):
        out += clean_batch(args, texts[i:i + args.batch])
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
