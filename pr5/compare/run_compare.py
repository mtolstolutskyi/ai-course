import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import documents, embeddings, index, keyword

TOP_K = 5


def position(hits, expected):
    for i, hit in enumerate(hits, 1):
        if hit.chunk.source == expected:
            return i, hit.score
    return None, None


def run_set(queries, sem_index, kw_index, use_filters, label):
    rows = []
    for q in queries:
        filters = q.get("фільтр") if use_filters else None
        if use_filters and not filters:
            continue
        row = {"run": label, "вид": q["вид"], "запит": q["запит"], "очікуваний": q["очікуваний_документ"], "фільтр": filters}
        started = time.perf_counter()
        vector = embeddings.embed_query(q["запит"])
        sem = index.search(sem_index, vector, top_k=TOP_K, filters=filters, threshold=None)
        sem_time = time.perf_counter() - started
        started = time.perf_counter()
        kw = keyword.search(kw_index, q["запит"], top_k=TOP_K, filters=filters)
        kw_time = time.perf_counter() - started
        for name, hits, spent in (("semantic", sem, sem_time), ("keyword", kw, kw_time)):
            pos, score = position(hits, q["очікуваний_документ"]) if q["очікуваний_документ"] else (None, None)
            row[name] = {
                "позиція": pos,
                "оцінка_першого": hits[0].score if hits else None,
                "оцінка_очікуваного": score,
                "вище": [h.chunk.source for h in hits[: (pos - 1 if pos else TOP_K)]][:3],
                "час_мс": round(spent * 1000, 1),
            }
        rows.append(row)
    return rows


def hits_at(rows, name, n):
    scored = [r for r in rows if r["очікуваний"]]
    return f"{sum(1 for r in scored if r[name]['позиція'] and r[name]['позиція'] <= n)}/{len(scored)}"


def main():
    queries = json.loads((ROOT / "compare" / "queries.json").read_text(encoding="utf-8"))["запити"]
    base = index.load()
    kw = keyword.build(base.chunks)
    embeddings.embed_query("прогрів")
    results = {}
    results["base"] = run_set(queries, base, kw, False, "base")
    results["filters"] = run_set(queries, base, kw, True, "filters")

    embeddings.USE_PREFIXES = False
    vectors = embeddings.embed_passages([c.text for c in base.chunks])
    no_prefix = index.build(base.chunks, vectors, embeddings.MODEL_NAME + " (без префіксів)")
    results["no_prefix"] = run_set(queries, no_prefix, kw, False, "no_prefix")

    summary = {}
    for label in ("base", "no_prefix"):
        summary[label] = {name: {"hit@1": hits_at(results[label], name, 1), "hit@3": hits_at(results[label], name, 3)}
                          for name in ("semantic", "keyword")}
    results["summary"] = summary
    (ROOT / "compare" / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    for label in ("base", "filters", "no_prefix"):
        print(f"--- {label}")
        for r in results[label]:
            s, k = r["semantic"], r["keyword"]
            print(f"{r['вид'][:22]:22} | sem {str(s['позиція']):4} {s['оцінка_першого']} | kw {str(k['позиція']):4} {k['оцінка_першого']} | {r['запит'][:40]}")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
