"""A synthetic corpus with realistic permissions, built from a seed.

It exists to measure search engines at 50,000 to 200,000 chunks, where nothing real is available
and nothing real may be committed. The text is made of real English words (from the embedding
model's own vocabulary) arranged into topics, so a real embedding model gives it topic structure,
but it is not natural prose. Recall measured on it may not transfer exactly to a real corpus.

What it contains, all derived from `CorpusSpec.seed` and the word list, with nothing stored:

* documents of 8 to 40 chunks, each about one topic;
* permissions: most documents are readable by a department (aligned with the topic, mostly) and a
  project group (independent of the topic), some by only one of them, and a few percent by the
  whole workspace;
* planted identifiers and numbers, each in one to a few chunks, for keyword search;
* callers who can see about 100%, 25%, 10% or 1% of the chunks, either through project groups
  (visibility spread across topics) or through department groups (visibility concentrated in a
  few topics, the hard case for a filtered graph search);
* held-out topic queries, written from the topic vocabularies but never copied from a chunk.

The first N chunks of a larger corpus are the same as the N-chunk corpus, so one embedding run
serves every size.
"""

import hashlib
import math
import uuid
from dataclasses import dataclass, field

import numpy as np

NAMESPACE = uuid.UUID("5d3f1f0e-6a54-4f3e-9d2b-0c7a1b4e8a11")

FUNCTION_WORDS = (
    "the of and to in for with on is are that this by from as at be or it its their which "
    "when where if not can will each other more than also into over under between"
).split()

# Shares of chunk positions drawn from each kind of word.
FUNCTION_SHARE = 0.42
COMMON_SHARE = 0.10

DEPARTMENT_ALIGNMENT = 0.85
WORKSPACE_SHARE = 0.005
BOTH_SHARE = 0.75
DEPT_ONLY_SHARE = 0.15

VISIBILITY_TARGETS = (1.0, 0.25, 0.10, 0.01)


@dataclass(frozen=True)
class CorpusSpec:
    seed: int = 7
    chunks: int = 200_000
    topics: int = 100
    projects: int = 150
    words_per_topic: int = 300
    common_words: int = 500
    words_per_chunk: int = 120
    identifier_share: float = 0.04
    number_share: float = 0.02


@dataclass(frozen=True)
class Fact:
    """A planted token and the chunks that contain it: the right answer to a keyword query."""

    token: str
    kind: str  # "identifier" or "number"
    plain: str  # the identifier written as separate words, or the number itself
    chunks: tuple[int, ...]


@dataclass(frozen=True)
class Caller:
    kind: str  # "all", "spread" or "concentrated"
    target: float
    principals: tuple[str, ...]
    departments: frozenset[int]
    visible: float  # the share of chunks this caller can read


@dataclass(frozen=True)
class TopicQuery:
    text: str
    topic: int
    index: int  # position in the full query pool, to find its embedding


@dataclass
class Corpus:
    spec: CorpusSpec
    tenant_id: uuid.UUID
    texts: list[str]
    chunk_doc: np.ndarray  # chunk index -> document index
    doc_topic: np.ndarray
    doc_principals: list[tuple[str, ...]]
    facts: list[Fact]
    topic_words: list[list[str]]
    vocabulary_digest: str
    _groups: dict[str, np.ndarray] = field(default_factory=dict, repr=False)

    def __len__(self) -> int:
        return len(self.texts)

    @property
    def workspace_principal(self) -> str:
        return f"workspace:{self.tenant_id}"

    def chunk_id(self, index: int) -> uuid.UUID:
        return uuid.uuid5(NAMESPACE, f"{self.spec.seed}:chunk:{index}")

    def document_id(self, doc: int) -> uuid.UUID:
        return uuid.uuid5(NAMESPACE, f"{self.spec.seed}:doc:{doc}")

    def principals_of(self, index: int) -> tuple[str, ...]:
        return self.doc_principals[int(self.chunk_doc[index])]

    def prefix(self, n: int) -> "Corpus":
        """The first n chunks, which are the same chunks the larger corpus starts with."""
        if n >= len(self):
            return self
        docs = int(self.chunk_doc[n - 1]) + 1
        facts = [f for f in self.facts if f.chunks[-1] < n]
        return Corpus(
            spec=CorpusSpec(**{**self.spec.__dict__, "chunks": n}),
            tenant_id=self.tenant_id,
            texts=self.texts[:n],
            chunk_doc=self.chunk_doc[:n],
            doc_topic=self.doc_topic[:docs],
            doc_principals=self.doc_principals[:docs],
            facts=facts,
            topic_words=self.topic_words,
            vocabulary_digest=self.vocabulary_digest,
        )

    def _group_chunks(self, principal: str) -> np.ndarray:
        got = self._groups.get(principal)
        if got is None:
            docs = np.array(
                [i for i, p in enumerate(self.doc_principals) if principal in p], dtype=np.int64
            )
            got = np.flatnonzero(np.isin(self.chunk_doc, docs))
            self._groups[principal] = got
        return got

    def visible_mask(self, principals: "tuple[str, ...] | list[str]") -> np.ndarray:
        mask = np.zeros(len(self), dtype=bool)
        for principal in principals:
            mask[self._group_chunks(principal)] = True
        return mask

    def callers(self, kind: str, target: float, count: int, seed: int = 11) -> list[Caller]:
        """Callers who see about `target` of the chunks, through groups of the given kind."""
        base = self.workspace_principal
        if kind == "all":
            every = [base, *self._all_groups("dept"), *self._all_groups("proj")]
            return [Caller("all", 1.0, tuple(every), frozenset(range(self.spec.topics)), 1.0)]
        prefix = "dept" if kind == "concentrated" else "proj"
        groups = self._all_groups(prefix)
        out: list[Caller] = []
        for i in range(count):
            rng = np.random.default_rng([seed, i, int(target * 1000), len(self)])
            order = [groups[j] for j in rng.permutation(len(groups))]
            mask = self.visible_mask([base])
            chosen: list[str] = []
            best: tuple[float, list[str], float] | None = None
            for group in order:
                mask[self._group_chunks(group)] = True
                chosen.append(group)
                share = float(mask.mean())
                gap = abs(math.log(max(share, 1e-9) / target))
                if best is None or gap < best[0]:
                    best = (gap, list(chosen), share)
                if share >= target:
                    break
            assert best is not None
            depts = frozenset(int(g.split("-")[1]) for g in best[1] if g.startswith("group:dept-"))
            out.append(Caller(kind, target, (base, *best[1]), depts, best[2]))
        return out

    def _all_groups(self, prefix: str) -> list[str]:
        seen = {p for ps in self.doc_principals for p in ps if p.startswith(f"group:{prefix}-")}
        return sorted(seen, key=lambda g: int(g.split("-")[1]))

    def queries_for(self, caller: Caller, pool: list[TopicQuery], count: int) -> list[TopicQuery]:
        """Topic queries for a caller. A concentrated caller asks about topics they cannot see,
        which is where a filtered graph search has the fewest reachable neighbours."""
        if caller.kind == "concentrated":
            pool = [q for q in pool if q.topic not in caller.departments]
        return pool[:count]


def vocabulary_from_tokenizer(path: str) -> list[str]:
    """Whole lower-case words of 4 to 12 letters from a WordPiece tokenizer file."""
    import json

    with open(path, encoding="utf-8") as fh:
        vocab = json.load(fh)["model"]["vocab"]
    words = [w for w in vocab if w.isascii() and w.isalpha() and w.islower() and 4 <= len(w) <= 12]
    return sorted(set(words))


def _cdf(n: int) -> np.ndarray:
    weights = 1.0 / np.arange(1, n + 1)
    return np.cumsum(weights / weights.sum())


def _pick(rng: np.random.Generator, cdf: np.ndarray, size: int) -> np.ndarray:
    return np.minimum(np.searchsorted(cdf, rng.random(size)), len(cdf) - 1)


def build_corpus(spec: CorpusSpec, words: list[str]) -> Corpus:
    if len(words) < spec.common_words + spec.words_per_topic * 2:
        raise ValueError("the word list is too short for this spec")
    digest = hashlib.sha256("\n".join(words).encode()).hexdigest()
    rng = np.random.default_rng([spec.seed, 0])
    order = rng.permutation(len(words))
    common = [words[i] for i in order[: spec.common_words]]
    rest = order[spec.common_words :]
    topic_words = [
        [words[i] for i in rng.choice(rest, size=spec.words_per_topic, replace=False)]
        for _ in range(spec.topics)
    ]
    topic_cdf = _cdf(spec.words_per_topic)
    common_cdf = _cdf(spec.common_words)
    tenant_id = uuid.uuid5(NAMESPACE, f"{spec.seed}:tenant")
    workspace = f"workspace:{tenant_id}"

    texts: list[str] = []
    chunk_doc: list[int] = []
    doc_topic: list[int] = []
    doc_principals: list[tuple[str, ...]] = []
    facts: list[Fact] = []
    used_tokens: set[str] = set()
    used_numbers: set[int] = set()

    doc = 0
    while len(texts) < spec.chunks:
        drng = np.random.default_rng([spec.seed, 1, doc])
        count = int(drng.integers(8, 41))
        topic = int(drng.integers(spec.topics))
        dept = topic if drng.random() < DEPARTMENT_ALIGNMENT else int(drng.integers(spec.topics))
        proj = int(drng.integers(spec.projects))
        roll = drng.random()
        if roll < WORKSPACE_SHARE:
            principals: tuple[str, ...] = (workspace,)
        elif roll < WORKSPACE_SHARE + BOTH_SHARE:
            principals = (f"group:dept-{dept}", f"group:proj-{proj}")
        elif roll < WORKSPACE_SHARE + BOTH_SHARE + DEPT_ONLY_SHARE:
            principals = (f"group:dept-{dept}",)
        else:
            principals = (f"group:proj-{proj}",)
        doc_topic.append(topic)
        doc_principals.append(principals)
        vocab = topic_words[topic]
        last_identifier: int | None = None  # position of the newest identifier in `facts`
        for _ in range(count):
            index = len(texts)
            if index >= spec.chunks:
                break
            crng = np.random.default_rng([spec.seed, 2, index])
            tokens = _chunk_tokens(crng, spec.words_per_chunk, vocab, topic_cdf, common, common_cdf)
            planted: list[str] = []
            if last_identifier is not None and crng.random() < 0.25:
                # The same identifier again in the next chunk of the document: two right answers.
                earlier = facts[last_identifier]
                planted.append(earlier.token)
                facts[last_identifier] = Fact(
                    earlier.token, "identifier", earlier.plain, (*earlier.chunks, index)
                )
                last_identifier = None
            elif crng.random() < spec.identifier_share:
                token, plain = _identifier(crng, vocab, used_tokens)
                facts.append(Fact(token, "identifier", plain, (index,)))
                last_identifier = len(facts) - 1
                planted.append(token)
            else:
                last_identifier = None
            if crng.random() < spec.number_share:
                number = _number(crng, used_numbers)
                facts.append(Fact(str(number), "number", str(number), (index,)))
                planted.append(f"ticket {number}")
            for item in planted:
                tokens.insert(int(crng.integers(len(tokens))), item)
            texts.append(_sentences(tokens))
            chunk_doc.append(doc)
        doc += 1
    return Corpus(
        spec=spec,
        tenant_id=tenant_id,
        texts=texts,
        chunk_doc=np.array(chunk_doc, dtype=np.int32),
        doc_topic=np.array(doc_topic, dtype=np.int32),
        doc_principals=doc_principals,
        facts=facts,
        topic_words=topic_words,
        vocabulary_digest=digest,
    )


def _chunk_tokens(
    rng: np.random.Generator,
    n: int,
    vocab: list[str],
    topic_cdf: np.ndarray,
    common: list[str],
    common_cdf: np.ndarray,
) -> list[str]:
    roll = rng.random(n)
    topic_pick = _pick(rng, topic_cdf, n)
    common_pick = _pick(rng, common_cdf, n)
    function_pick = rng.integers(len(FUNCTION_WORDS), size=n)
    out: list[str] = []
    for i in range(n):
        if roll[i] < FUNCTION_SHARE:
            out.append(FUNCTION_WORDS[function_pick[i]])
        elif roll[i] < FUNCTION_SHARE + COMMON_SHARE:
            out.append(common[common_pick[i]])
        else:
            out.append(vocab[topic_pick[i]])
    return out


def _sentences(tokens: list[str]) -> str:
    out: list[str] = []
    for start in range(0, len(tokens), 20):
        # No capitals are added: a planted identifier must reach the index exactly as written.
        out.append(" ".join(tokens[start : start + 20]) + ".")
    return " ".join(out)


def _identifier(rng: np.random.Generator, vocab: list[str], used: set[str]) -> tuple[str, str]:
    while True:
        picked = [vocab[int(i)] for i in rng.integers(len(vocab), size=int(rng.integers(2, 5)))]
        style = int(rng.integers(3))
        if style == 0:
            token = "_".join(picked)
        elif style == 1:
            token = picked[0] + "".join(w.capitalize() for w in picked[1:])
        else:
            token = "_".join(picked) + f"_v{int(rng.integers(2, 10))}"
        if token not in used:
            used.add(token)
            plain = " ".join(picked)
            return token, plain


def _number(rng: np.random.Generator, used: set[int]) -> int:
    while True:
        number = int(rng.integers(10_000, 99_999))
        if number not in used:
            used.add(number)
            return number


def topic_queries(corpus: Corpus, count: int, seed: int = 23) -> list[TopicQuery]:
    """Held-out queries: words drawn from a topic's vocabulary, never copied from a chunk."""
    rng = np.random.default_rng([seed, 0])
    cdf = _cdf(corpus.spec.words_per_topic)
    out: list[TopicQuery] = []
    for position in range(count):
        topic = int(rng.integers(corpus.spec.topics))
        picked = _pick(rng, cdf, int(rng.integers(6, 11)))
        text = " ".join(corpus.topic_words[topic][i] for i in picked)
        out.append(TopicQuery(text, topic, position))
    return out
