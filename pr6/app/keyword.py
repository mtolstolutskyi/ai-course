import re
from dataclasses import dataclass, field

from rank_bm25 import BM25Okapi

from .documents import Chunk
from .index import DEFAULT_TOP_K, Hit, check_filters, matches

STEM_LENGTH = 6
STOP_WORDS = {"і", "й", "та", "в", "у", "на", "з", "із", "до", "по", "за", "що", "як", "чи", "не", "а",
              "або", "це", "від", "для", "про", "якщо", "можна", "мені", "я"}
APOSTROPHES = str.maketrans({"’": "ʼ", "'": "ʼ", "`": "ʼ"})
WORD = re.compile("[0-9a-zа-щьюяґєіїʼ]+(?:-[0-9a-zа-щьюяґєії]+)*")


@dataclass
class KeywordIndex:
    chunks: list[Chunk]
    extra: dict = field(default_factory=dict)


def tokenize(text: str) -> list[str]:
    text = text.lower().translate(APOSTROPHES)
    tokens = []
    for word in WORD.findall(text):
        word = word.replace("ʼ", "")
        if not word or word in STOP_WORDS:
            continue
        if word.isalpha() and len(word) > STEM_LENGTH:
            word = word[:STEM_LENGTH]
        tokens.append(word)
    return tokens


def build(chunks: list[Chunk]) -> KeywordIndex:
    corpus = [tokenize(c.text) for c in chunks]
    return KeywordIndex(chunks=chunks, extra={"bm25": BM25Okapi(corpus)})


def search(
    index: KeywordIndex,
    query: str,
    top_k: int = DEFAULT_TOP_K,
    filters: dict | None = None,
) -> list[Hit]:
    filters = check_filters(filters)
    tokens = tokenize(query)
    if not tokens:
        return []
    scores = index.extra["bm25"].get_scores(tokens)
    ranked = sorted(range(len(index.chunks)), key=lambda i: -scores[i])
    hits = []
    for i in ranked:
        if scores[i] <= 0:
            break
        if not matches(index.chunks[i].metadata, filters):
            continue
        hits.append(Hit(chunk=index.chunks[i], score=round(float(scores[i]), 3)))
        if len(hits) >= top_k:
            break
    return hits
