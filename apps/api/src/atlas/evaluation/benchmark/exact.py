"""Exact nearest neighbours over the chunks a caller may read: the answer key for recall.

Approximate search is scored against this. Vectors are unit length (the embedding model
normalises them), so the dot product is the cosine similarity.
"""

import numpy as np


def top_k(
    vectors: np.ndarray, mask: np.ndarray, queries: np.ndarray, k: int
) -> tuple[np.ndarray, np.ndarray]:
    """Indices and scores of the k nearest visible chunks for every query, best first.

    Rows are padded with -1 when fewer than k chunks are visible.
    """
    visible = np.flatnonzero(mask)
    ids = np.full((len(queries), k), -1, dtype=np.int64)
    scores = np.full((len(queries), k), -np.inf, dtype=np.float32)
    if len(visible) == 0:
        return ids, scores
    subset = vectors[visible]
    width = min(k, len(visible))
    for start in range(0, len(queries), 256):
        block = queries[start : start + 256]
        sims = block @ subset.T
        part = np.argpartition(-sims, width - 1, axis=1)[:, :width]
        part_scores = np.take_along_axis(sims, part, axis=1)
        order = np.argsort(-part_scores, axis=1)
        part = np.take_along_axis(part, order, axis=1)
        ids[start : start + len(block), :width] = visible[part]
        scores[start : start + len(block), :width] = np.take_along_axis(sims, part, axis=1)
    return ids, scores


def recall_at_k(found: list[int], exact: np.ndarray, k: int) -> float:
    """The share of the exact top k that the engine returned. 1.0 when nothing was visible."""
    wanted = {int(i) for i in exact[:k] if i >= 0}
    if not wanted:
        return 1.0
    return len(wanted & set(found[:k])) / len(wanted)
