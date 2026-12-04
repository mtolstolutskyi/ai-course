import os
from functools import lru_cache

import numpy as np
from dotenv import load_dotenv

load_dotenv()

MODEL_NAME = os.getenv("EMBEDDING_MODEL", "intfloat/multilingual-e5-small")
USE_PREFIXES = os.getenv("EMBEDDING_PREFIXES", "1") == "1"
BATCH_SIZE = 32


@lru_cache(maxsize=1)
def get_model():
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(MODEL_NAME, device="cpu")


def _prefix(kind: str) -> str:
    if USE_PREFIXES and "e5" in MODEL_NAME:
        return f"{kind}: "
    return ""


def embed_passages(texts: list[str]) -> np.ndarray:
    model = get_model()
    prefix = _prefix("passage")
    vectors = model.encode([prefix + t for t in texts], batch_size=BATCH_SIZE,
                           normalize_embeddings=True, show_progress_bar=False)
    return np.asarray(vectors, dtype=np.float32)


def embed_query(text: str) -> np.ndarray:
    model = get_model()
    vector = model.encode([_prefix("query") + text], normalize_embeddings=True, show_progress_bar=False)
    return np.asarray(vector[0], dtype=np.float32)
