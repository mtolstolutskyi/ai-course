import argparse
import datetime
import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from app import settings as config
from app.models import TaskCard
from app.similar import ApiEmbedder, HashEmbedder, SimilarFinder, card_text, cosine
from app.storage import DEMO_SUBJECTS

NAMES = dict(DEMO_SUBJECTS)


def text(item: dict) -> str:
    return card_text(NAMES[item["subject"]], item["title"], item["work_numbers"], item["requirements"])


def evaluate(embedder, data: dict, threshold: float) -> dict:
    stored, queries = data["stored"], data["queries"]
    vectors = embedder.embed([text(s) for s in stored] + [text(q) for q in queries])
    tasks = [{**s, "vector": v, "done": False, "deadline_date": None} for s, v in zip(stored, vectors)]
    finder = SimilarFinder(embedder, threshold, 3)
    rows = []
    for q, v in zip(queries, vectors[len(stored):]):
        ranked = sorted(tasks, key=lambda t: -cosine(v, t["vector"]))
        semantic = [(t["id"], round(cosine(v, t["vector"]), 3)) for t in ranked[:3]]
        card = TaskCard(title=q["title"], work_numbers=q["work_numbers"], deadline_quote=None, deliverables=[],
                        requirements=q["requirements"], missing=[])
        combined = [s.task_id for s in finder.match(card, q["subject"], v, tasks)]
        rows.append({"id": q["id"], "kind": q["kind"], "expect": q["expect"], "semantic_top3": semantic,
                     "combined": combined})
    positive = [r for r in rows if r["expect"]]
    negative = [r for r in rows if not r["expect"]]
    return {
        "embedder": f"{embedder.name}:{embedder.model}", "threshold": threshold,
        "semantic_hit1": sum(r["semantic_top3"][0][0] == r["expect"] for r in positive) / len(positive),
        "semantic_hit3": sum(r["expect"] in [i for i, _ in r["semantic_top3"]] for r in positive) / len(positive),
        "combined_hit1": sum(bool(r["combined"]) and r["combined"][0] == r["expect"] for r in positive) / len(positive),
        "combined_false_match": sum(bool(r["combined"]) for r in negative) / len(negative),
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", action="store_true", help="також ембедінги через API (2 виклики)")
    parser.add_argument("--out", default=str(PROJECT / "eval" / "runs" / "similar.json"))
    args = parser.parse_args()
    data = json.loads((PROJECT / "eval" / "similar_pairs.json").read_text(encoding="utf-8"))
    settings = config.reset()
    results = [evaluate(HashEmbedder(), data, 0.55)]
    if args.api:
        api = ApiEmbedder(settings.llm_base_url, settings.llm_api_key, settings.embed_model, settings.embed_dimensions, 20)
        results.append(evaluate(api, data, settings.similar_threshold))
    for r in results:
        print(f"{r['embedder']:<40} поріг {r['threshold']}: семантика hit@1 {r['semantic_hit1']:.2f}, hit@3 "
              f"{r['semantic_hit3']:.2f}; разом із правилами hit@1 {r['combined_hit1']:.2f}, "
              f"хибні збіги {r['combined_false_match']:.2f}")
        for row in r["rows"]:
            print(f"   {row['id']:<4} {row['kind']:<17} очікувано {str(row['expect']):<5} семантика {row['semantic_top3']}"
                  f"  разом {row['combined']}")
    Path(args.out).write_text(json.dumps({"created": datetime.datetime.now().isoformat(timespec="seconds"),
                                          "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
