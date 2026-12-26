"""What the tests of a check of two files share (CGL-285): Word files made of paragraphs, and a
scorer whose vectors stand for meanings, so no test needs a model."""

import io
import math

import docx

from coglossa.testing.fake_scorer import FakeScorer

# original -> translation, each with a meaning of its own
FRENCH = [
    "Chapitre un",
    "Le chat dort sur la chaise.",
    "Il pleut depuis ce matin.",
    "La mairie est fermée.",
    "Le train part à midi.",
    "Fin de l'histoire.",
]
ENGLISH = [
    "Chapter One",
    "The cat is sleeping on the chair.",
    "It has been raining since this morning.",
    "The town hall is closed.",
    "The train leaves at noon.",
    "End of the story.",
]
DIMS = 256


class MeaningScorer(FakeScorer):
    """A line's vector is its meaning's direction, the same for an original and its translation;
    a text of several lines is the normalised sum of theirs. `close`: how much of another
    line's meaning a line has, as {line: (other, cosine)}. A line it doesn't know has a meaning of
    its own."""

    def __init__(self, *, close: dict[str, tuple[str, float]] | None = None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.close = close or {}
        self.directions = {t: k for pair in (FRENCH, ENGLISH) for k, t in enumerate(pair)}

    def same(self, *texts: str) -> None:
        for text in texts:
            self.directions[text] = self._direction(texts[0])

    def _direction(self, line: str) -> int:
        return self.directions.setdefault(line, len(self.directions) + 1)

    def _line(self, line: str) -> list[float]:
        vector = [0.0] * DIMS
        if line in self.close:
            other, cosine = self.close[line]
            vector[self._direction(other)] = cosine
            vector[self._direction(line)] = math.sqrt(1 - cosine**2)
        else:
            vector[self._direction(line)] = 1.0
        return vector

    async def embed(self, texts: list[str]) -> list[list[float]]:
        await super().embed(texts)
        found = []
        for text in texts:
            total = [sum(parts) for parts in zip(*map(self._line, text.split("\n")), strict=True)]
            norm = math.sqrt(sum(v * v for v in total))
            found.append([v / norm for v in total])
        return found


def word(*paragraphs: str, headings: int = 0) -> bytes:
    """A Word file; the first `headings` paragraphs are headings."""
    document = docx.Document()
    for k, text in enumerate(paragraphs):
        if k < headings:
            document.add_heading(text, level=1)
        else:
            document.add_paragraph(text)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()
