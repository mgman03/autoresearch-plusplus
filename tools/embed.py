# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["fastembed>=0.4"]
# ///
"""Local text embedder for arpp's semantic search.

Protocol: a JSON list of strings on stdin -> a JSON list of vectors on stdout.
Runs a small ONNX model on CPU (no GPU, no PyTorch). The model (~70 MB) is downloaded
on first use and cached by fastembed. Invoked by arpp as `uv run --quiet tools/embed.py`,
which builds an isolated environment automatically.

Backends:
    uv run --quiet tools/embed.py --model BAAI/bge-base-en-v1.5        # fastembed (ONNX on CPU)
    python3 tools/embed.py --backend ollama --model qwen3-embedding:0.6b   # Ollama, stdlib only

Choose the model with --model (default BAAI/bge-base-en-v1.5, 208 MB; BAAI/bge-small-en-v1.5 is
63 MB and somewhat less accurate). Models are cached in ~/.cache/arpp/models ($ARPP_MODEL_CACHE).

Loading the model takes ~0.4 s while embedding a query takes ~5 ms, so the first call also
starts a small background server that keeps the model loaded (unix socket under .arpp/)
and exits after ARPP_EMBED_IDLE seconds without requests (default 600). Later calls are
answered by it in a few milliseconds. ARPP_EMBED_SERVER=0 disables the server.
"""
import fcntl
import hashlib
import json
import os
import socket
import subprocess
import sys
import urllib.request

MODEL = (sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv
         else os.environ.get("ARPP_EMBED_MODEL", "BAAI/bge-base-en-v1.5"))
CACHE = os.environ.get("ARPP_MODEL_CACHE", os.path.expanduser("~/.cache/arpp/models"))
STATE = os.path.join(os.getcwd(), ".arpp")
SOCK = os.path.join(STATE, f"embed-{hashlib.sha256(MODEL.encode()).hexdigest()[:10]}.sock")
if len(SOCK) > 100:  # unix socket paths are limited to ~104 bytes; fall back to a short one
    SOCK = os.path.join("/tmp", f"arpp-embed-{hashlib.sha256((STATE + MODEL).encode()).hexdigest()[:16]}.sock")
IDLE = float(os.environ.get("ARPP_EMBED_IDLE", "600"))
USE_SERVER = os.environ.get("ARPP_EMBED_SERVER", "1") != "0" and os.path.isdir(STATE)
BACKEND = sys.argv[sys.argv.index("--backend") + 1] if "--backend" in sys.argv else "fastembed"
OLLAMA = os.environ.get("OLLAMA_HOST", "http://localhost:11434")


def embed_ollama(texts):
    """Ollama keeps models loaded itself, so no helper server is needed on this path."""
    body = json.dumps({"model": MODEL, "input": texts}).encode()
    req = urllib.request.Request(f"{OLLAMA}/api/embed", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)["embeddings"]


def embed_local(texts):
    from fastembed import TextEmbedding

    return [[round(float(x), 5) for x in v] for v in TextEmbedding(MODEL, cache_dir=CACHE).embed(texts)]


def ask_server(texts):
    """Vectors from a running server, or None if there is none."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(60)
            s.connect(SOCK)
            s.sendall((json.dumps(texts) + "\n").encode())
            data = s.makefile("rb").readline()
        return json.loads(data) if data else None
    except (OSError, ValueError):
        return None


def serve():
    lock = open(SOCK + ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one server per model
    except OSError:
        return
    from fastembed import TextEmbedding

    model = TextEmbedding(MODEL, cache_dir=CACHE)
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK)
    srv.listen(16)
    srv.settimeout(IDLE)
    try:
        while True:
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                break
            with conn:
                try:
                    texts = json.loads(conn.makefile("rb").readline())
                    vecs = [[round(float(x), 5) for x in v] for v in model.embed(texts)] if texts else []
                    conn.sendall((json.dumps(vecs) + "\n").encode())
                except (OSError, ValueError):
                    continue
    finally:
        srv.close()
        if os.path.exists(SOCK):
            os.unlink(SOCK)


def start_server():
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "--serve", "--model", MODEL], cwd=os.getcwd(),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def main():
    if "--serve" in sys.argv:
        serve()
        return
    texts = json.load(sys.stdin)
    if not texts:
        print("[]")
        return
    if BACKEND == "ollama":
        print(json.dumps(embed_ollama(texts)))
        return
    vecs = ask_server(texts) if USE_SERVER else None
    if vecs is None:
        vecs = embed_local(texts)
        if USE_SERVER:
            start_server()
    print(json.dumps(vecs))


if __name__ == "__main__":
    main()
