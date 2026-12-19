"""60 题 A/B 对照测试（语料锚定版）。

流程：
  1. 每条题先在索引里定位「依据所在页」（命中全部 must_have 的片段）
  2. 分别以 RAG / 直答 两种模式提问
  3. 自动判分：答案是否包含 must_have 关键词（覆盖率 + 全中率）
  4. 输出逐题结果与分类汇总

用法：
  python scripts/ab_test_v2.py            # 全量 60 题
  python scripts/ab_test_v2.py --limit 5  # 先跑 5 题
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BASE = "http://127.0.0.1:8000"
QFILE = ROOT / "data/eval/questions_v2.csv"
OUTDIR = ROOT / "data/eval/results"


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").lower()


def ask(question: str, use_rag: bool, top_k: int = 5) -> tuple[str, int, float]:
    payload = json.dumps({"question": question, "use_rag": use_rag, "top_k": top_k}).encode()
    req = urllib.request.Request(BASE + "/api/ask", data=payload,
                                 headers={"Content-Type": "application/json"})
    text, sources, retrieval = "", 0, 0.0
    with urllib.request.urlopen(req, timeout=180) as r:
        for raw in r:
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            ev = json.loads(line[5:])
            if ev["type"] == "delta":
                text += ev["text"]
            elif ev["type"] == "sources":
                sources = len(ev["sources"])
            elif ev["type"] == "done":
                retrieval = ev.get("retrieval_ms", 0)
    return text, sources, retrieval


def score(answer: str, keys: list[str]) -> tuple[float, bool]:
    """每个要点可用 | 给出多个同义写法，命中任一即算该要点得分。"""
    a = norm(answer)
    groups = [k.split("|") for k in keys]
    hit = sum(1 for g in groups if any(norm(alt) in a for alt in g))
    return (hit / len(groups) if groups else 0.0), hit == len(groups)


def locate(question: str, keys: list[str]) -> tuple[str, str, str]:
    """在库里找依据所在页（人工核校前只是候选）"""
    from app.service import RAGService
    svc = RAGService.get()
    for h in svc.retriever.retrieve(question, 20):
        text = norm(h["text"])
        if all(any(norm(alt) in text for alt in k.split("|")) for k in keys):
            m = h["meta"]
            return Path(m.get("source", "")).name, str(m.get("page", "")), m.get("heading_path", "")
    return "", "", ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--types", default="", help="只跑某类，逗号分隔")
    ap.add_argument("--classes", default="", help="按知识来源过滤：独有/版本/通用")
    ap.add_argument("--rag-top-k", type=int, default=5)
    args = ap.parse_args()

    rows = list(csv.DictReader(open(QFILE, encoding="utf-8-sig")))
    if args.classes:
        keep = {c.strip() for c in args.classes.split(",")}
        rows = [r for r in rows if r["class"] in keep]
    if args.types:
        keep = {t.strip() for t in args.types.split(",")}
        rows = [r for r in rows if r["type"] in keep]
    if args.limit:
        rows = rows[: args.limit]

    OUTDIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_csv = OUTDIR / f"ab_v2_{stamp}.csv"
    results = []

    for i, r in enumerate(rows, 1):
        keys = [k.strip() for k in r["must_have"].split(";") if k.strip()]
        t0 = time.perf_counter()
        a_text, a_src, a_retr = ask(r["question"], True, args.rag_top_k)
        b_text, _, _ = ask(r["question"], False)
        cost = time.perf_counter() - t0

        a_cov, a_full = score(a_text, keys)
        b_cov, b_full = score(b_text, keys)
        file, page, heading = locate(r["question"], keys)

        results.append({
            "id": r["id"], "type": r["type"], "class": r["class"],
            "question": r["question"], "gold_answer": r["gold_answer"],
            "must_have": r["must_have"],
            "gold_file": file, "gold_page": page, "gold_heading": heading,
            "rag_coverage": round(a_cov, 2), "rag_all": int(a_full),
            "rag_sources": a_src, "rag_retrieval_ms": round(a_retr),
            "direct_coverage": round(b_cov, 2), "direct_all": int(b_full),
            "rag_answer": a_text, "direct_answer": b_text,
        })
        print(f"[{i}/{len(rows)}] {r['id']} {r['type']}/{r['class']} "
              f"RAG {a_cov:.0%} 直答 {b_cov:.0%} ({cost:.0f}s)")

    with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
        w.writeheader()
        w.writerows(results)

    def summarize(key_name):
        groups = defaultdict(list)
        for x in results:
            groups[x[key_name]].append(x)
        out = {}
        for g, items in groups.items():
            n = len(items)
            out[g] = {
                "题数": n,
                "RAG 平均覆盖": round(sum(i["rag_coverage"] for i in items) / n, 3),
                "直答 平均覆盖": round(sum(i["direct_coverage"] for i in items) / n, 3),
                "RAG 全中": sum(i["rag_all"] for i in items),
                "直答 全中": sum(i["direct_all"] for i in items),
            }
        return out

    overall = {
        "题数": len(results),
        "RAG 平均覆盖": round(sum(i["rag_coverage"] for i in results) / len(results), 3),
        "直答 平均覆盖": round(sum(i["direct_coverage"] for i in results) / len(results), 3),
        "RAG 全中率": round(sum(i["rag_all"] for i in results) / len(results), 3),
        "直答 全中率": round(sum(i["direct_all"] for i in results) / len(results), 3),
    }
    summary = {"time": stamp, "overall": overall,
               "by_type": summarize("type"), "by_class": summarize("class")}
    (OUTDIR / f"ab_v2_{stamp}_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n== 总体 ==")
    print(json.dumps(overall, ensure_ascii=False, indent=2))
    print("\n== 按题型 ==")
    print(json.dumps(summary["by_type"], ensure_ascii=False, indent=2))
    print("\n== 按知识来源 ==")
    print(json.dumps(summary["by_class"], ensure_ascii=False, indent=2))
    print(f"\n结果：{out_csv}")


if __name__ == "__main__":
    main()
