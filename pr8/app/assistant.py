import json
import logging
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

from . import llm, tools

load_dotenv()

MAX_ROUNDS = int(os.getenv("TOOL_MAX_ROUNDS", "3"))
MAX_CALLS_PER_ROUND = 4
WRITE_TOOLS = {"create_return"}
LIMIT_TEXT = ("Не вдалося підготувати відповідь за відведену кількість кроків. "
              "Спробуйте поставити питання коротше або зверніться до оператора.")

log = logging.getLogger("assistant")


@dataclass
class ToolTrace:
    round: int
    name: str
    arguments: str
    status: str
    reason: str | None = None
    result: dict | list | str | None = None
    elapsed: float | None = None


@dataclass
class Answer:
    text: str
    calls: list[ToolTrace] = field(default_factory=list)
    rounds: int = 0
    stopped: str = "answer"
    model: str | None = None
    elapsed: dict = field(default_factory=dict)
    usage: dict | None = None


class EmptyQuestion(ValueError):
    pass


def answer(question: str, customer_id: str) -> Answer:
    question = (question or "").strip()
    if not question:
        raise EmptyQuestion("порожнє питання")
    ctx = tools.Context(customer_id=customer_id)
    messages = llm.build_messages(question[:2000])
    specs = tools.specs()
    result = Answer(text="", elapsed={"model": 0.0, "tools": 0.0}, usage={"prompt_tokens": 0, "completion_tokens": 0})

    while result.rounds < MAX_ROUNDS:
        result.rounds += 1
        last = result.rounds == MAX_ROUNDS
        reply = llm.chat(messages, specs, tool_choice="none" if last else "auto")
        result.model = reply["model"]
        result.elapsed["model"] = round(result.elapsed["model"] + reply["elapsed"], 3)
        for key in result.usage:
            result.usage[key] += reply["usage"][key]
        if not reply["tool_calls"]:
            result.text = reply["text"].strip()
            result.stopped = "answer" if result.text else "empty"
            break
        messages.append(reply["message"])
        writes_seen = 0
        for n, call in enumerate(reply["tool_calls"]):
            if n >= MAX_CALLS_PER_ROUND:
                tool_result = tools.ToolResult("rejected", {"error": "забагато викликів за раз"}, "понад ліміт викликів за звертання")
                elapsed = 0.0
            elif call["name"] in WRITE_TOOLS and (writes_seen or len(reply["tool_calls"]) > 1):
                writes_seen += 1
                tool_result = tools.ToolResult("rejected", {"error": "заявка на повернення виконується окремим кроком, без інших викликів"},
                                               "дія зі зміною разом з іншими викликами")
                elapsed = 0.0
            else:
                tool_result, elapsed = tools.timed_call(call["name"], call["arguments"], ctx)
            result.elapsed["tools"] = round(result.elapsed["tools"] + elapsed, 4)
            result.calls.append(ToolTrace(result.rounds, call["name"], call["arguments"], tool_result.status,
                                          tool_result.reason, tool_result.content, elapsed))
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": json.dumps(tool_result.content, ensure_ascii=False)})
    else:
        result.stopped = "limit"

    if not result.text:
        result.text = LIMIT_TEXT
        if result.stopped == "answer":
            result.stopped = "limit"
    log.info("customer=%s rounds=%d stopped=%s calls=%s", customer_id, result.rounds, result.stopped,
             [(c.name, c.status) for c in result.calls])
    return result
