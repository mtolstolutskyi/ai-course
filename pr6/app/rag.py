import logging
import time
from dataclasses import dataclass, field

from . import llm, retrieval
from .index import Hit, SearchIndex
from .keyword import KeywordIndex
from .retrieval import Source

log = logging.getLogger("rag")

NOT_FOUND_TEXT = ("На жаль, у базі знань магазину немає інформації на це питання. "
                  "Можу передати ваше звернення оператору.")
UNVERIFIED_TEXT = ("Не вдалося підтвердити відповідь документами бази знань. "
                   "Передаю ваше питання оператору, він відповість протягом робочого дня.")

MAX_QUESTION_LENGTH = 1000


class EmptyQuestion(ValueError):
    pass


class QuestionTooLong(ValueError):
    pass


@dataclass
class Answer:
    text: str
    found: bool
    sources: list[Source] = field(default_factory=list)
    retrieved: list[Hit] = field(default_factory=list)
    model: str | None = None
    elapsed: dict = field(default_factory=dict)
    usage: dict | None = None
    context: str = ""
    model_found: bool | None = None
    bad_refs: list[int] = field(default_factory=list)


def answer(
    question: str,
    index: SearchIndex,
    keyword_index: KeywordIndex | None,
    filters: dict | None = None,
) -> Answer:
    question = (question or "").strip()
    if not question:
        raise EmptyQuestion("порожнє питання")
    if len(question) > MAX_QUESTION_LENGTH:
        raise QuestionTooLong("питання занадто довге")

    started = time.perf_counter()
    hits = retrieval.retrieve(question, index, keyword_index, filters)
    context, sources = retrieval.build_context(hits)
    elapsed = {"retrieval": round(time.perf_counter() - started, 3)}

    if not sources:
        return Answer(text=NOT_FOUND_TEXT, found=False, retrieved=hits, elapsed=elapsed)

    reply = llm.ask(question, context)
    elapsed["generation"] = reply["elapsed"]
    result = reply["result"]

    by_ref = {s.ref: s for s in sources}
    cited = [by_ref[r] for r in result["sources"] if r in by_ref]
    bad = [r for r in result["sources"] if r not in by_ref]
    if bad:
        log.warning("model cited missing sources: %s", bad)

    found = result["found"] and bool(cited)
    text = result["answer"]
    if result["found"] and not cited:
        text = UNVERIFIED_TEXT
    if not result["found"]:
        cited = []

    return Answer(
        text=text,
        found=found,
        sources=cited,
        retrieved=hits,
        model=reply["model"],
        elapsed=elapsed,
        usage=reply["usage"],
        context=context,
        model_found=result["found"],
        bad_refs=bad,
    )
