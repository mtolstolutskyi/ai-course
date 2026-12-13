import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import llm, schema

MODES = ["vague", "structured", "context"]
SMALL_BUDGET = 1100
PAUSE = 7


class QuotaExhausted(Exception):
    pass


def run_one(text, history, context, mode):
    row = {"mode": mode, "text": text, "model": llm.MODEL}
    try:
        answer = llm.ask(text, history, context, mode=mode)
        result = answer["result"]
        row.update(result=result, usage=answer["usage"], estimated=answer["estimated_prompt_tokens"],
                   elapsed=answer["elapsed"], attempts=answer["attempts"])
        if mode == "vague":
            try:
                schema.validate(answer["raw"])
                row["schema_ok"] = True
            except schema.SchemaError as error:
                row["schema_ok"] = False
                row["schema_error"] = str(error)
        else:
            row["schema_ok"] = True
    except llm.LLMError as error:
        row.update(error=error.user_message, detail=str(error.detail)[:300], schema_ok=False)
        if "PerDay" in str(error.detail):
            raise QuotaExhausted(str(error.detail)[:200])
    print(f"{mode:10} {row.get('elapsed', '-'):>5} {row.get('usage', '')} {text[:50]}", flush=True)
    time.sleep(PAUSE)
    return row


def run_dialog(dialog, context, mode):
    history = []
    rows = []
    for text in dialog["репліки"]:
        row = run_one(text, history, context, mode)
        rows.append(row)
        reply = row.get("result", {}).get("reply", row.get("error", ""))
        history += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
    return rows


def finish(results, context, only_modes):
    for item in results["requests"]:
        if "error" in item and item["mode"] in only_modes:
            fresh = run_one(item["text"], [], context, item["mode"])
            fresh["kind"] = item["kind"]
            item.clear()
            item.update(fresh)
    for dialog in results["dialogs"]:
        mode = "context" if dialog["mode"].startswith("context") else dialog["mode"]
        if dialog["mode"] not in only_modes:
            continue
        history = []
        for turn in dialog["turns"]:
            if "error" in turn:
                fresh = run_one(turn["text"], history if mode == "context" else [], context, mode)
                turn.clear()
                turn.update(fresh)
            reply = turn.get("result", {}).get("reply", turn.get("error", ""))
            history += [{"role": "user", "content": turn["text"]}, {"role": "assistant", "content": reply}]
    return results


def main():
    if "--finish" in sys.argv:
        modes = sys.argv[sys.argv.index("--finish") + 1].split(";")
        if "--model" in sys.argv:
            llm.MODEL = sys.argv[sys.argv.index("--model") + 1]
        if any(m.startswith("context, бюджет") for m in modes):
            llm.TOKEN_BUDGET = SMALL_BUDGET
        out = ROOT / "compare" / "results.json"
        results = json.loads(out.read_text(encoding="utf-8"))
        context = (ROOT / "context.md").read_text(encoding="utf-8")
        try:
            finish(results, context, modes)
        except QuotaExhausted as error:
            print("Добовий ліміт вичерпано:", error)
        out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Оновлено", out)
        return
    data = json.loads((ROOT / "compare" / "requests.json").read_text(encoding="utf-8"))
    context = (ROOT / "context.md").read_text(encoding="utf-8")
    results = {"requests": [], "dialogs": []}
    for mode in MODES:
        for item in data["звернення"]:
            row = run_one(item["текст"], [], context, mode)
            row["kind"] = item["вид"]
            results["requests"].append(row)
        for dialog in data["діалоги"]:
            results["dialogs"].append({"mode": mode, "kind": dialog["вид"], "turns": run_dialog(dialog, context, mode)})
    llm.TOKEN_BUDGET = SMALL_BUDGET
    for dialog in data["діалоги"]:
        results["dialogs"].append({"mode": f"context, бюджет {SMALL_BUDGET}", "kind": dialog["вид"],
                                   "turns": run_dialog(dialog, context, "context")})
    out = ROOT / "compare" / "results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Збережено {out}")


if __name__ == "__main__":
    main()
