"""Finding prior work: TF-IDF word matching fused with optional embedding (meaning) matching.

The embedding model is an external command ([search] embed in arpp.toml) that reads a
JSON list of strings and prints a JSON list of vectors; core/embed.py runs a small local
model. Vectors are cached in .arpp/ so only new text is ever embedded.
"""
import array
import difflib
import functools
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from collections import Counter

from .ledger import locked
from .paths import ROOT, STATE
from .state import known_areas, known_tags
from .text import searchable
from .util import name_key

STOP = set("a an the and or of to in on for with is are be by as at it its this that from into than then "
           "not no we our they them use using via if so do does was were will can may".split())

# math.sumprod (Python 3.12+) computes dot products in C; fall back to a generator on 3.11.
dot = getattr(math, "sumprod", None) or (lambda a, b: sum(x * y for x, y in zip(a, b)))


# ---------------------------------------------------------------- text and documents

def tokens(text):
    out = []
    for w in re.findall(r"[a-z0-9]+", searchable(text).lower()):
        if w in STOP or len(w) < 2:
            continue
        for suf in ("ing", "es", "ed", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                w = w[: -len(suf)]
                break
        out.append(w)
    return out


@functools.lru_cache(maxsize=1 << 16)
def token_set(text):
    return frozenset(tokens(text))


# Plan fields of every profile, most informative first: on equal matches, snippets prefer the earlier.
PLAN_FIELDS = ("lesson", "reason", "hypothesis", "title", "evidence", "description", "change", "criteria",
               "acceptance", "risks")
MAIN_FIELDS = ("hypothesis", "title")          # what a piece of work tries, in one line


def exp_fields(e):
    f = {k: e.get(k) or "" for k in PLAN_FIELDS}
    f["lesson"] = f["lesson"] or e.get("auto_lesson", "")
    f["reviews"] = " ".join(r["text"] for r in e["reviews"])
    f["handoffs"] = " ".join(h.get("text", "") for h in e["handoffs"])
    f["tags"] = " ".join(e.get("tags") or [])
    f["area"], f["id"] = e["area"], e["id"]
    return f


def corpus(s, kinds=("exp", "msg", "idea")):
    docs = []
    if "exp" in kinds:
        for e in s["experiments"].values():
            docs.append({"kind": "exp", "id": e["id"], "agent": e["agent"], "ts": e["ts"], "exp": e,
                         "fields": exp_fields(e)})
    if "msg" in kinds:
        for m in s["messages"]:
            if m["kind"] == "msg":
                docs.append({"kind": "msg", "id": f"msg {m['ts']}", "agent": m["agent"], "ts": m["ts"],
                             "exp": None, "fields": {"text": m["text"]}})
    if "idea" in kinds:
        for i in s["ideas"].values():
            if i["status"] != "dropped":
                docs.append({"kind": "idea", "id": f"idea #{i['n']}", "agent": i["agent"], "ts": i["ts"],
                             "exp": None, "idea": i,
                             "fields": {"text": i["text"], "why": i["why"], "area": i["area"]}})
    return docs


def semantic_text(d):
    """What gets embedded: the parts of a record that say what was tried and learned."""
    f = d["fields"]
    if d["kind"] == "msg":
        return searchable(f["text"])
    if d["kind"] == "idea":
        return searchable(". ".join(x for x in (f["area"], f["text"], f["why"]) if x))
    return searchable(". ".join(x for x in (f["area"], f["hypothesis"], f["title"], f["evidence"], f["description"],
                                            f["change"], f["lesson"], f["tags"]) if x))


def mentions(docs, query):
    """What names the same thing as the query: a word with three or more digits in it (scored_0230, also as 0230).
    Newest first. Ranking by meaning can't tell scored_0230 from scored_0283."""
    names = [n for n in re.findall(r"\w*\d{3,}\w*", query)]
    if not names:
        return []
    short = [re.search(r"\d{3,}$", n) for n in names]
    found = [re.compile(r"(?<![A-Za-z0-9])(?:" + re.escape(n) + (f"|{m[0]}" if m and len(m[0]) > 3 else "") + r")(?![A-Za-z0-9])")
             for n, m in zip(names, short)]
    hits = [d for d in docs if all(f.search(" ".join(str(v) for v in d["fields"].values() if v)) for f in found)]
    return sorted(hits, key=lambda d: d["ts"], reverse=True)


def snippet(doc, text, width=110):
    terms = set(tokens(text))
    best, best_hits = "", -1
    for name, val in doc["fields"].items():
        if not val or name == "id":
            continue
        hits = sum(1 for t in tokens(val) if t in terms)
        if hits > best_hits:
            best, best_hits = f"{name}: {val}", hits
    main = next((k for k in MAIN_FIELDS if doc["fields"].get(k)), None)
    if best_hits == 0 and main:                              # matched on meaning only: show what was tried
        best = f"{main}: {doc['fields'][main]}"
    best = " ".join(best.split())
    return best if len(best) <= width else best[: width - 1] + "…"


class Index:
    """TF-IDF with cosine similarity: small, dependency-free, good enough for a research log."""

    def __init__(self, docs):
        self.docs = docs
        toks = [tokens(" ".join(d["fields"].values())) for d in docs]
        df = Counter(w for t in toks for w in set(t))
        self.idf = {w: math.log((len(docs) + 1) / (c + 1)) + 1 for w, c in df.items()}
        self.vecs = [self.vector(t) for t in toks]

    def vector(self, toks):
        tf = Counter(toks)
        top = max(self.idf.values(), default=1.0)
        v = {w: (1 + math.log(c)) * self.idf.get(w, top) for w, c in tf.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {w: x / norm for w, x in v.items()}

    def query(self, text, keep=lambda d: True):
        q = self.vector(tokens(text))
        hits = [(sum(q[w] * v.get(w, 0.0) for w in q), d) for d, v in zip(self.docs, self.vecs) if keep(d)]
        return sorted([h for h in hits if h[0] > 0], key=lambda h: -h[0])


# ---------------------------------------------------------------- embeddings

_embed_warned = []


def embed_store(cmd):
    """Binary embedding cache for one embed command: a keys file plus packed float32 vectors."""
    h = hashlib.sha256(cmd.encode()).hexdigest()[:12]
    return STATE / f"embeddings-{h}.keys", STATE / f"embeddings-{h}.f32"


def load_embeddings(cmd):
    """{key: vector}. Tolerates a write cut short by a killed process (counts are reconciled)."""
    kp, vp = embed_store(cmd)
    if not kp.exists() or not vp.exists():
        return {}
    lines = kp.read_text().splitlines()
    if not lines or not lines[0].startswith("#dim "):
        return {}
    dim, keys = int(lines[0][5:]), lines[1:]
    vec = array.array("f")
    vec.frombytes(vp.read_bytes()[: len(keys) * dim * 4])
    n = min(len(keys), len(vec) // dim)
    return {keys[i]: vec[i * dim:(i + 1) * dim] for i in range(n)}


def save_embeddings(cmd, rows):
    """Append (key, unit vector) rows that are not stored yet. Call with the ledger lock held."""
    kp, vp = embed_store(cmd)
    dim = len(rows[0][1])
    lines = kp.read_text().splitlines() if kp.exists() else []
    if not lines or lines[0] != f"#dim {dim}":
        lines = [f"#dim {dim}"]
    keys = lines[1:]
    n = min(len(keys), (vp.stat().st_size if vp.exists() else 0) // (dim * 4))
    keys, have = keys[:n], set(keys[:n])  # drop a half-written tail before appending
    new = [(k, v) for k, v in dict(rows).items() if k not in have]
    if not new and len(lines) - 1 == n:
        return
    with open(vp, "ab" if n else "wb") as f:
        f.truncate(n * dim * 4)
        f.seek(0, os.SEEK_END)
        for _, v in new:
            f.write(array.array("f", v).tobytes())
    kp.write_text("\n".join([f"#dim {dim}"] + keys + [k for k, _ in new]) + "\n")


def embed_texts(cfg, texts):
    """Unit vectors for texts via the [search] embed command, cached. None if unavailable."""
    cmd = cfg["search"]["embed"]
    if not cmd or not texts:
        return None
    key = lambda t: hashlib.sha256(t.encode()).hexdigest()[:24]
    cache = load_embeddings(cmd)
    missing = list(dict.fromkeys(t for t in texts if key(t) not in cache))
    if missing:
        vecs = run_embedder(cfg, cmd, missing)
        if vecs is None:
            return None
        rows = []
        for t, v in zip(missing, vecs):
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            cache[key(t)] = [x / norm for x in v]
            rows.append((key(t), cache[key(t)]))
        with locked():
            save_embeddings(cmd, rows)
    return [cache[key(t)] for t in texts]


def run_embedder(cfg, cmd, texts):
    try:
        cmd = cmd.replace("{arpp}", str(Path(__file__).resolve().parent.parent))   # the arpp package
        p = subprocess.run(shlex.split(cmd), cwd=ROOT, input=json.dumps(texts), capture_output=True,
                           text=True, timeout=cfg["search"]["timeout_s"])
        vecs = json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 else None
        if not vecs or len(vecs) != len(texts):
            raise ValueError(p.stderr.strip()[-300:] or f"exit {p.returncode}")
        return vecs
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        if not _embed_warned:
            _embed_warned.append(1)
            reason = str(e).splitlines()[-1] if str(e) else type(e).__name__
            print(f"arpp: semantic search unavailable ({reason}); matching words only. "
                  "Set [search] embed = \"\" to silence.", file=sys.stderr)
        return None


# ---------------------------------------------------------------- ranking

def ranked(cfg, idx, queries, keep=lambda d: True, semantic_min=None):
    """Fuse word and meaning rankings over several phrasings (reciprocal rank fusion).
    Each hit is {"doc", "rrf", "words", "meaning"}; meaning is None without embeddings."""
    queries = [q for q in queries if q.strip()]
    floor = cfg["search"]["semantic_min"] if semantic_min is None else semantic_min
    fused = {}

    def add(doc, rank, words=None, meaning=None):
        e = fused.setdefault(doc["id"], {"doc": doc, "rrf": 0.0, "words": 0.0, "meaning": None})
        e["rrf"] += 1 / (60 + rank)
        if words is not None:
            e["words"] = max(e["words"], words)
        if meaning is not None:
            e["meaning"] = max(e["meaning"] or 0.0, meaning)

    for q in queries:
        for rank, (sc, d) in enumerate(idx.query(q, keep)):
            add(d, rank, words=sc)
    vecs = embed_texts(cfg, [semantic_text(d) for d in idx.docs] + [searchable(q) for q in queries]) \
        if idx.docs else None
    if vecs:
        docs_v, qs_v = vecs[: len(idx.docs)], vecs[len(idx.docs):]
        for qv in qs_v:
            hits = sorted(((dot(qv, dv), d) for d, dv in zip(idx.docs, docs_v) if keep(d)), key=lambda h: -h[0])
            for rank, (sc, d) in enumerate(h for h in hits if h[0] >= floor):
                add(d, rank, meaning=sc)
    return sorted(fused.values(), key=lambda e: -e["rrf"])


def match_label(hit):
    m = f" · meaning {hit['meaning']:.2f}" if hit["meaning"] is not None else ""
    return f"words {hit['words']:.2f}{m}"


def closest_experiments(cfg, s, text, exclude=(), kinds=("exp",)):
    """The earlier experiments closest to `text`, best first. Each hit gets `very_similar` when
    a score clears the duplicate thresholds. On a real research history fixed thresholds were
    unreliable (related and unrelated pairs overlap), while the top few by rank contained a
    related experiment for about half of all plans, so callers should show the top few."""
    idx = Index(corpus(s, kinds))
    hits = ranked(cfg, idx, [text], lambda d: d["id"] not in exclude)
    sc = cfg["search"]
    for h in hits:
        h["very_similar"] = h["words"] >= sc["lexical_duplicate"] or (h["meaning"] or 0) >= sc["semantic_duplicate"]
    return hits


# ---------------------------------------------------------------- areas and tags

def similar_areas(s, area):
    key = name_key(area)
    return [a for a in known_areas(s) if a != area and
            (name_key(a) == key or difflib.SequenceMatcher(None, name_key(a), key).ratio() >= 0.8)]


def norm_tag(t):
    """Tags and area names are lowercase words joined by hyphens: 'Local Search' -> 'local-search'."""
    return re.sub(r"[\s_]+", "-", t.strip().lower())


norm_area = norm_tag


def parse_tags(text):
    return [norm_tag(t) for t in (text or "").split(",") if t.strip()]


def new_tag_warnings(s, tags):
    known = known_tags(s)
    out = []
    for t in tags:
        if t not in known:
            near = [k for k in known if difflib.SequenceMatcher(None, name_key(k), name_key(t)).ratio() >= 0.85]
            if near:
                out.append(f"⚠ new tag '{t}' looks like existing {', '.join(near)}; prefer the existing one")
    return out
