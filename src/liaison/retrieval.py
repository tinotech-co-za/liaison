"""The librarian: BM25 over context entries.

Dependency-free on purpose. An embedding model would retrieve slightly better
and would drag a provider dependency into a tool whose entire premise is that
it does not depend on a provider. BM25 is boring, offline, instant, and good
enough over a corpus of a few thousand short entries.

The librarian routes. It does not infer ownership or invent context: it returns
entries that exist, ranked, with their provenance attached.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable

from .schema import Entry

_TOKEN = re.compile(r"[a-z0-9_]+")

_STOP = {
    "a",
    "an",
    "the",
    "and",
    "or",
    "but",
    "if",
    "of",
    "to",
    "in",
    "on",
    "for",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "it",
    "its",
    "this",
    "that",
    "with",
    "as",
    "at",
    "by",
    "we",
    "i",
    "you",
    "do",
    "does",
    "did",
    "not",
}

# Kinds that answer "what should I do next" get a small nudge. A decision is
# almost always more useful to a resuming session than an artifact note.
_KIND_BOOST = {
    "decision": 1.25,
    "state": 1.20,
    "question": 1.15,
    "fact": 1.0,
    "artifact": 0.9,
    "boundary": 0.6,
    # Raw captured turns must never outrank an entry someone curated on
    # purpose. They are there so nothing is lost, not to lead the answer.
    "transcript": 0.5,
    "conversation": 0.5,
    # A watcher saying "nothing changed" is a health signal, not context. It
    # should be countable and invisible unless explicitly asked for by kind.
    "heartbeat": 0.1,
}


def _stem(token: str) -> str:
    """Deliberately crude suffix stripping.

    No Porter stemmer, no NLTK. Over a corpus of short technical notes the only
    misses that matter in practice are plurals and verb endings -- "payments"
    vs "payment", "routing" vs "route". Handling those four suffixes recovers
    most of the recall a real stemmer would, at zero dependency cost.
    """
    for suffix in ("ization", "ations", "ation", "ingly", "edly", "ing", "ies", "ed", "es", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            base = token[: -len(suffix)]
            if suffix == "ies":
                return base + "y"
            return base
    return token


def tokenize(text: str) -> list[str]:
    return [_stem(t) for t in _TOKEN.findall(text.lower()) if t not in _STOP and len(t) > 1]


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = docs
        self.n = len(docs)
        self.doc_len = [len(d) for d in docs]
        self.avgdl = (sum(self.doc_len) / self.n) if self.n else 0.0
        self.tf = [Counter(d) for d in docs]
        df: Counter = Counter()
        for d in docs:
            df.update(set(d))
        self.idf = {term: math.log(1 + (self.n - c + 0.5) / (c + 0.5)) for term, c in df.items()}

    def score(self, query_tokens: list[str], i: int) -> float:
        if not self.n:
            return 0.0
        tf, dl, total = self.tf[i], self.doc_len[i], 0.0
        for term in query_tokens:
            f = tf.get(term, 0)
            if not f:
                continue
            idf = self.idf.get(term, 0.0)
            denom = f + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1))
            total += idf * (f * (self.k1 + 1)) / denom
        return total


def search(
    entries: Iterable[Entry],
    query: str,
    limit: int = 8,
    kinds: Iterable[str] | None = None,
    include_superseded_ids: set[str] | None = None,
) -> list[tuple[Entry, float]]:
    """Rank entries against a query. Returns (entry, score), best first.

    Superseded entries are not dropped -- sometimes you need to know what the
    old decision was -- but they are heavily demoted so they never outrank the
    decision that replaced them.
    """
    pool = list(entries)
    if kinds:
        wanted = set(kinds)
        pool = [e for e in pool if e.kind in wanted]
    else:
        # Heartbeats are only returned when a caller asks for that kind by
        # name. A scheduled "nothing changed" must never push out real work.
        pool = [e for e in pool if e.kind != "heartbeat"]
    if not pool:
        return []

    dead = include_superseded_ids or set()
    docs = [tokenize(e.searchable_text()) for e in pool]
    bm25 = BM25(docs)
    q = tokenize(query)
    if not q:
        return []

    scored: list[tuple[Entry, float]] = []
    for i, entry in enumerate(pool):
        s = bm25.score(q, i) * _KIND_BOOST.get(entry.kind, 1.0)
        if entry.id in dead:
            s *= 0.15
        if s > 0:
            scored.append((entry, s))

    scored.sort(key=lambda t: (-t[1], t[0].created_at))
    return scored[:limit]
