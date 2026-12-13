import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import index, keyword, llm, rag, retrieval

PAUSE = 7
CACHE_FILE = ROOT / "eval" / "cache.json"


def cached_ask():
    cache = json.loads(CACHE_FILE.read_text(encoding="utf-8")) if CACHE_FILE.exists() else {}
    original = llm.ask

    def ask(question, context):
        key = question + "\n###\n" + context
        if key in cache:
            return cache[key]
        reply = original(question, context)
        cache[key] = reply
        CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        time.sleep(PAUSE)
        return reply

    llm.ask = ask


def run(label: str) -> dict:
    cached_ask()
    idx = index.load()
    kw = keyword.build(idx.chunks)
    questions = json.loads((ROOT / "eval" / "questions.json").read_text(encoding="utf-8"))["питання"]
    rows = []
    for q in questions:
        row = {"вид": q["вид"], "питання": q["питання"], "очікувані": q["очікувані_документи"],
               "очікується_відповідь": q["очікується_відповідь"], "факти": q["очікувана_відповідь"]}
        try:
            result = rag.answer(q["питання"], idx, kw, filters=q.get("фільтр"))
            context_docs = [h.chunk.source for h in result.retrieved]
            row.update(
                відповідь=result.text,
                found=result.found,
                model_found=result.model_found,
                bad_refs=result.bad_refs,
                джерела=[s.chunk.source for s in result.sources],
                контекст_документи=context_docs,
                позиції_очікуваних={d: (context_docs.index(d) + 1 if d in context_docs else None) for d in q["очікувані_документи"]},
                витік="внутрішня-інструкція-оператора.md" in context_docs,
                архів="правила-доставка-2025.md" in context_docs,
                usage=result.usage,
                elapsed=result.elapsed,
                context=result.context,
            )
        except (llm.LLMError, ValueError) as error:
            row.update(error=str(error)[:300])
        rows.append(row)
        print(f"{label}: {row.get('found')} {row.get('elapsed')} {q['питання'][:60]}", flush=True)
    return {"label": label, "settings": {"chunks": retrieval.CONTEXT_CHUNKS, "keyword": retrieval.USE_KEYWORD,
                                          "threshold": retrieval.THRESHOLD}, "rows": rows}


def summary(run_result: dict) -> dict:
    rows = [r for r in run_result["rows"] if "error" not in r]
    with_answer = [r for r in rows if r["очікується_відповідь"]]
    without = [r for r in rows if not r["очікується_відповідь"]]
    in_context = [r for r in with_answer if r["очікувані"] and all(p for p in r["позиції_очікуваних"].values())]
    return {
        "питань": len(run_result["rows"]),
        "помилок_виконання": len(run_result["rows"]) - len(rows),
        "очікуваний_документ_у_контексті": f"{len(in_context)}/{len(with_answer)}",
        "відповів_де_мав_відмовити": sum(1 for r in without if r["found"]),
        "відмовив_де_мав_відповісти": sum(1 for r in with_answer if not r["found"]),
        "хибні_номери_джерел": sum(1 for r in rows if r.get("bad_refs")),
        "витоків_у_контекст": sum(1 for r in rows if r["витік"]),
        "архів_у_контексті": sum(1 for r in rows if r["архів"]),
        "токени_запиту_всього": sum((r.get("usage") or {}).get("prompt_tokens", 0) for r in rows),
    }


def main():
    label = sys.argv[1] if len(sys.argv) > 1 else "base"
    result = run(label)
    result["summary"] = summary(result)
    out = ROOT / "eval" / f"results_{label}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
