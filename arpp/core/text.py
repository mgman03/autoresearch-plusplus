"""Making agents' notes searchable: splitting run-together words.

Agents often write words without spaces ("fullriskDijkstra led84ownfueland1error"). Word
matching treats such a run as one unknown word, and embedding models only half cope. Two
passes fix most of it: split at case and digit boundaries, then split long letter runs into
the most likely sequence of English words, using a word-frequency list and Zipf's law (the
method of wordninja, whose MIT-licensed word list is bundled in data/).

Measured on a real 118-experiment research history, the dictionary pass raised top-5
recall of related earlier work from 61% to 70%, and of finding-by-description from 41% to 50%.
"""
import functools
import gzip
import math
import re
from pathlib import Path

WORDS = Path(__file__).with_name("data") / "words.txt.gz"
RUN_TOGETHER = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")
LONG_RUN = re.compile(r"[A-Za-z]{8,}")
GLUED = re.compile(r"\b\w*(?:[a-z]{2}[A-Z][a-z]|[A-Za-z]\d+[a-z]{2})\w*\b")


@functools.lru_cache(maxsize=1)
def _costs():
    """Word -> cost (negative log probability under Zipf's law), and the longest word length."""
    with gzip.open(WORDS, "rt") as f:
        words = f.read().split()
    log_n = math.log(len(words))
    costs = {w: math.log((i + 1) * log_n) for i, w in enumerate(words)}
    return costs, max(map(len, words))


_project_words = {}      # extra vocabulary: names agents already write as separate words
_identifiers = set()     # names from the code under research: never split


def learn(words=(), identifiers=()):
    """Teach the splitter project vocabulary ('Ryth', 'Tavi') and code identifiers to keep whole."""
    new = {w.lower() for w in words if len(w) >= 3} - set(_project_words)
    ident = set(identifiers) - _identifiers
    if new or ident:
        _project_words.update({w: 6.0 for w in new})   # about as cheap as a common English word
        _identifiers.update(ident)
        segment_word.cache_clear()
        searchable.cache_clear()


@functools.lru_cache(maxsize=1 << 16)
def segment_word(run):
    """Most likely split of one run of letters into words: 'ownfueland' -> 'own fuel and'.
    Original capitalisation is kept. Runs that are already one word come back unchanged."""
    costs, longest = _costs()
    low = run.lower()
    best = [(0.0, 0)]  # best[i] = (cost of the best split of low[:i], length of its last word)
    for i in range(1, len(low) + 1):
        best.append(min((best[i - k][0] + _project_words.get(low[i - k:i], costs.get(low[i - k:i], 9e9)), k)
                        for k in range(1, min(i, longest) + 1)))
    parts, i = [], len(low)
    while i > 0:
        k = best[i][1]
        parts.append(run[i - k:i])
        i -= k
    return " ".join(reversed(parts))


@functools.lru_cache(maxsize=1 << 14)
def searchable(text):
    """Text with run-together words split apart, for matching and embedding (never stored)."""
    text = RUN_TOGETHER.sub(" ", text)
    return LONG_RUN.sub(lambda m: segment_word(m.group(0)), text) if WORDS.exists() else text


def run_together(text):
    """Words in `text` that look like several words written without spaces."""
    return [w for w in GLUED.findall(text or "") if not re.fullmatch(r"[a-z]+\d+", w)]


CODE_SPAN = re.compile(r"`[^`]*`")
CODE_CHARS = re.compile(r"[_./\\()\[\]{}:=<>@#$]")
LABEL = re.compile(r"\b([A-Za-z]{1,2}) (\d+)\b")   # keep short labels such as v18, M89, r2 together


def tidy(text):
    """Split clearly run-together words before text is stored: 'fullriskDijkstra led84own'
    -> 'full risk Dijkstra led 84 own'. Only words with a case or digit change inside are
    touched; code spans, paths and identifiers are left alone. Returns (text, changed words)."""
    if not text or not run_together(text):
        return text, []
    changed, out, last = [], [], 0
    for span in CODE_SPAN.finditer(text + "``"):          # process the text between code spans
        out.append(_tidy_plain(text[last:span.start()], changed))
        out.append(text[span.start():span.end()] if span.start() < len(text) else "")
        last = span.end()
    return "".join(out), changed


def _tidy_plain(text, changed):
    def fix(m):
        word = m.group(0)
        if CODE_CHARS.search(word) or re.fullmatch(r"[a-z]+\d+", word) or word in _identifiers:
            return word
        # The word is already known to be glued, so split shorter letter runs than search does.
        parts = RUN_TOGETHER.sub(" ", word)
        new = LABEL.sub(r"\1\2", re.sub(r"[A-Za-z]{5,}", lambda m: segment_word(m.group(0)), parts))
        if new != word:
            changed.append((word, new))
        return new
    return GLUED.sub(fix, text)
