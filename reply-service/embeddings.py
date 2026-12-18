"""
Shared embedding helper for the RAG retrieval layer.

Uses a local sentence-transformers model, so embedding doesn't need an
extra API key or incur per-call cost even at high message volume. Runs
fine on CPU for this workload (short messages, batched).
"""
import os
import numpy as np
from dotenv import load_dotenv
from sentence_transformers import SentenceTransformer

load_dotenv()

_MODEL_NAME = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")  # 384-dim, fast, good enough for short chat text
_model = None


def get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        _model = SentenceTransformer(_MODEL_NAME)
    return _model


def embed_text(text: str) -> np.ndarray:
    """Embed a single string. Returns a normalized (unit-length) vector so
    dot product == cosine similarity."""
    return get_model().encode(text, normalize_embeddings=True)


def embed_texts(texts: list[str]) -> np.ndarray:
    """Batch embed — much faster than calling embed_text in a loop when
    seeding or backfilling many rows at once."""
    if not texts:
        return np.empty((0, 384), dtype=np.float32)
    return get_model().encode(
        texts, normalize_embeddings=True, batch_size=64, show_progress_bar=False
    )


def to_blob(vec: np.ndarray) -> bytes:
    """Serialize a vector to bytes for storage in a SQLite BLOB column."""
    return np.asarray(vec, dtype=np.float32).tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)


def cosine_sim_matrix(query_vec: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    """query_vec: (dim,) normalized. matrix: (n, dim) normalized rows.
    Since both are unit-normalized, a plain dot product is cosine similarity."""
    if matrix.shape[0] == 0:
        return np.empty((0,), dtype=np.float32)
    return matrix @ query_vec
