"""LaBSE cross-lingual sentence similarity (sentence-transformers/LaBSE, Apache-2.0)."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np


class LabseEmbedder:
    def __init__(self, model: Any, *, batch_size: int = 32, name: str = "labse") -> None:
        self.model = model
        self.batch_size = batch_size
        self.name = name

    @classmethod
    def from_pretrained(
        cls, path: str, *, device: str = "cpu", batch_size: int = 32
    ) -> "LabseEmbedder":
        import sentence_transformers

        model = sentence_transformers.SentenceTransformer(
            path, device=device, local_files_only=True
        )
        return cls(model, batch_size=batch_size, name=Path(path).name)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Unit-length vectors, one per text (CGL-92); a blank text gets zeros."""
        wanted = [t for t in dict.fromkeys(texts) if t.strip()]
        vectors = (
            self.model.encode(
                wanted,
                batch_size=self.batch_size,
                normalize_embeddings=True,
                convert_to_numpy=True,
            )
            if wanted
            else np.zeros((0, 0))
        )
        index = {t: i for i, t in enumerate(wanted)}
        width = vectors.shape[1] if wanted else 0
        zeros = [0.0] * width
        return [[float(v) for v in vectors[index[t]]] if t in index else list(zeros) for t in texts]

    def similarity(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        texts = list(dict.fromkeys(t for pair in pairs for t in pair if t.strip()))
        if not texts:
            return [0.0] * len(pairs)
        vectors = self.model.encode(
            texts, batch_size=self.batch_size, normalize_embeddings=True, convert_to_numpy=True
        )
        index = {t: i for i, t in enumerate(texts)}
        sims: list[float] = []
        for a, b in pairs:
            if not a.strip() or not b.strip():
                sims.append(0.0)
                continue
            cos = float(np.dot(vectors[index[a]], vectors[index[b]]))
            sims.append(max(-1.0, min(1.0, cos)))
        return sims
