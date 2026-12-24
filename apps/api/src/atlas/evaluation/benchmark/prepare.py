"""Build the benchmark corpus and its embeddings on disk.

    python -m atlas.evaluation.benchmark.prepare --chunks 200000 --out evals/synthetic/cache

Writes `corpus-<seed>.npz` (texts and structure are rebuilt from the seed, so only the vectors
are stored) and `vectors-<seed>-<model>.npy`. The embedding of 200,000 chunks takes about half an
hour on a laptop, so it saves its progress and carries on where it stopped if it is interrupted.
Nothing here is committed: the files are derived from the seed and the model.
"""

import argparse
import re
import sys
import time
from pathlib import Path

import numpy as np

from atlas.evaluation.benchmark.corpus import (
    Corpus,
    CorpusSpec,
    build_corpus,
    topic_queries,
    vocabulary_from_tokenizer,
)

BATCH = 512


def find_tokenizer() -> Path:
    """The tokenizer file that the embedding model downloaded to its cache."""
    import tempfile

    roots = [Path(tempfile.gettempdir()) / "fastembed_cache", Path.home() / ".cache" / "fastembed"]
    for root in roots:
        found = sorted(root.glob("models--*bge-small-en-v1.5*/snapshots/*/tokenizer.json"))
        if found:
            return found[0]
    raise SystemExit(
        "The embedding model is not downloaded yet. Run one ingest or embed call first."
    )


def load_corpus(spec: CorpusSpec) -> Corpus:
    return build_corpus(spec, vocabulary_from_tokenizer(str(find_tokenizer())))


def _slug(model: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")


def embed_corpus(corpus: Corpus, model: str, out: Path) -> np.ndarray:
    """Vectors for every chunk, written to a .npy file in blocks so that a stop loses little."""
    from fastembed import TextEmbedding

    path = out / f"vectors-{corpus.spec.seed}-{_slug(model)}.npy"
    n = len(corpus)
    embedder = TextEmbedding(model)
    dim = len(next(iter(embedder.embed(["probe"]))))
    progress = path.with_suffix(".progress")
    done = int(progress.read_text()) if progress.exists() and path.exists() else 0
    if path.exists() and np.load(path, mmap_mode="r").shape == (n, dim):
        vectors = np.load(path, mmap_mode="r+")
    else:
        done = 0
        vectors = np.lib.format.open_memmap(path, mode="w+", dtype=np.float32, shape=(n, dim))
    began = time.monotonic()
    for start in range(done, n, BATCH):
        block = corpus.texts[start : start + BATCH]
        vectors[start : start + len(block)] = np.array(list(embedder.embed(block, batch_size=64)))
        if (start // BATCH) % 20 == 0 or start + BATCH >= n:
            vectors.flush()
            progress.write_text(str(min(start + BATCH, n)))
            rate = (start + len(block) - done) / max(time.monotonic() - began, 1e-9)
            print(f"embedded {start + len(block)}/{n} ({rate:.0f} chunks/s)", flush=True)
    vectors.flush()
    return np.asarray(vectors)


def embed_queries(texts: list[str], model: str) -> np.ndarray:
    from fastembed import TextEmbedding

    embedder = TextEmbedding(model)
    return np.array([np.asarray(v, dtype=np.float32) for v in embedder.query_embed(texts)])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--chunks", type=int, default=200_000)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--model", default="BAAI/bge-small-en-v1.5")
    parser.add_argument("--out", type=Path, default=Path("evals/synthetic/cache"))
    parser.add_argument("--time-only", type=int, default=0, help="time this many chunks and stop")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    corpus = load_corpus(CorpusSpec(seed=args.seed, chunks=args.chunks))
    print(
        f"{len(corpus)} chunks, {len(corpus.doc_principals)} documents, {len(corpus.facts)} facts"
    )
    if args.time_only:
        from fastembed import TextEmbedding

        embedder = TextEmbedding(args.model)
        began = time.monotonic()
        list(embedder.embed(corpus.texts[: args.time_only], batch_size=64))
        took = time.monotonic() - began
        print(f"{args.time_only} chunks in {took:.1f} s: {args.time_only / took:.0f} chunks/s")
        return 0
    embed_corpus(corpus, args.model, args.out)
    queries = topic_queries(corpus, 3000)
    np.save(
        args.out / f"queries-{args.seed}-{_slug(args.model)}.npy",
        embed_queries([q.text for q in queries], args.model),
    )
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
