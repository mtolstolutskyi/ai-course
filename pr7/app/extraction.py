import logging
import time
from dataclasses import dataclass, field

from . import images, llm, rules
from .rules import Issue

log = logging.getLogger("extraction")

CORE_FIELDS = ["number", "total", "items"]


@dataclass
class Result:
    decision: str
    reasons: list[str] = field(default_factory=list)
    document: dict | None = None
    issues: list[Issue] = field(default_factory=list)
    image: dict = field(default_factory=dict)
    model: str | None = None
    elapsed: dict = field(default_factory=dict)
    usage: dict | None = None
    raw: str | None = None


def decide(document: dict, issues: list[Issue]) -> tuple[str, list[str]]:
    if document.get("document_type") != "рахунок":
        return "reject", ["це не рахунок на оплату"]
    if all(not document.get(name) for name in CORE_FIELDS):
        return "reject", ["з документа не вдалося взяти ні номера, ні позицій, ні суми"]
    errors = [i for i in issues if i.severity == "error"]
    if errors:
        reasons = []
        for issue in errors:
            text = f"{issue.field}: {issue.message}"
            if text not in reasons:
                reasons.append(text)
        return "review", reasons
    warnings = [f"{i.field}: {i.message}" for i in issues]
    return "auto", ["усі перевірки пройдено"] + warnings


def process(content: bytes) -> Result:
    elapsed = {}
    started = time.perf_counter()
    image = images.prepare(content)
    elapsed["prepare"] = round(time.perf_counter() - started, 3)

    reply = llm.extract(image)
    elapsed["extract"] = reply["elapsed"]

    started = time.perf_counter()
    document = reply["document"]
    issues = rules.check(document)
    decision, reasons = decide(document, issues)
    elapsed["checks"] = round(time.perf_counter() - started, 4)

    log.info("decision=%s issues=%s", decision, [i.rule for i in issues])
    return Result(
        decision=decision,
        reasons=reasons,
        document=document,
        issues=issues,
        image={"original": image.original, "sent": image.sent},
        model=reply["model"],
        elapsed=elapsed,
        usage=reply["usage"],
        raw=reply["raw"],
    )
