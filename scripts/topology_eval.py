"""拓扑场景题库评测：RAG vs 直答，自动约束点判分 + 人工评审表导出。

用法：
    python scripts/topology_eval.py                 # 跑全部 60 题
    python scripts/topology_eval.py --count 5       # 只跑前 5 题（冒烟测试）
    python scripts/topology_eval.py --ids TOP-T01-01,TOP-T01-02

输出：
    data/eval/results/topology_eval_<时间>.json   自动判分与逐题答案
    data/eval/results/topology_manual_review.csv  人工评审表（含 0-100 分列）
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config
from app.evaluator import _match_groups, _norm

WEIGHTS = {"拓扑理解": 0.20, "参数正确性": 0.25, "目标达成": 0.40, "解释与依据": 0.15}


def _match_points(text: str, points: list[dict]) -> tuple[list[str], list[str]]:
    hits, missing = [], []
    a = _norm(text)
    for rp in points:
        alts = [str(x).strip() for x in rp.get("alternatives", []) if str(x).strip()]
        label = str(rp.get("point", ""))
        if not alts:
            continue
        if any(_norm(x) in a for x in alts):
            hits.append(label)
        else:
            missing.append(label)
    return hits, missing


def _check_deps(text: str, deps: list[dict]) -> list[dict]:
    """检查依赖关系中 before 是否出现在 after 之后（能定位到才判）。"""
    a = _norm(text)
    out = []
    for d in deps or []:
        b, af = _norm(str(d.get("before", ""))), _norm(str(d.get("after", "")))
        if not b or not af:
            continue
        pb, pa = a.find(b), a.find(af)
        if pb >= 0 and pa >= 0:
            out.append({"before": d.get("before"), "after": d.get("after"),
                        "ok": pb < pa})
    return out


async def run_one(svc, i: int, it: dict, sem: asyncio.Semaphore):
    async with sem:
        q = it["question"]
        hits = await asyncio.to_thread(svc.retrieve_cached, q, 5, None)
        t0 = time.perf_counter()
        rag = ""
        try:
            async for d in svc.generator.astream(q, hits, True, None, None):
                rag += d
        except Exception as e:
            rag = f"[生成失败] {e}"
        rag_ms = round((time.perf_counter() - t0) * 1000)
        t1 = time.perf_counter()
        direct = ""
        try:
            async for d in svc.generator.astream(q, [], False, None, None):
                direct += d
        except Exception as e:
            direct = f"[生成失败] {e}"
        direct_ms = round((time.perf_counter() - t1) * 1000)

        pts = it.get("required_points", [])
        r_hit, r_miss = _match_points(rag, pts)
        d_hit, d_miss = _match_points(direct, pts)
        ctx = "\n".join(h.get("text", "") for h in hits)
        c_hit, _ = _match_points(ctx, pts)
        r_all = len(r_hit) == len(pts) and len(pts) > 0
        d_all = len(d_hit) == len(pts) and len(pts) > 0
        forbidden = it.get("forbidden") or []
        if forbidden:
            rag_norm = _norm(rag)
            r_all = r_all and not any(_norm(x) in rag_norm for x in forbidden)
        cites = [int(x) for x in __import__("re").findall(r"\[(\d{1,2})\]", rag)]
        valid = sum(1 for n in cites if 1 <= n <= len(hits))
        gold_file = f"{it.get('topology_id', '')}.md"
        rank = 0
        for idx, h in enumerate(hits, 1):
            if h.get("meta", {}).get("file", "") == gold_file:
                rank = idx
                break
        return i, {
            "id": it["id"], "type": it.get("type", ""), "topology_id": it.get("topology_id", ""),
            "question": q, "gold_answer": it.get("gold_answer", ""),
            "rag_answer": rag, "direct_answer": direct,
            "points": len(pts),
            "rag_hits": r_hit, "rag_missing": r_miss,
            "direct_hits": d_hit, "direct_missing": d_miss,
            "rag_constraint_rate": round(len(r_hit) / len(pts), 3) if pts else 0.0,
            "direct_constraint_rate": round(len(d_hit) / len(pts), 3) if pts else 0.0,
            "rag_goal": int(r_all), "direct_goal": int(d_all),
            "evidence_cov": round(len(c_hit) / len(pts), 3) if pts else 0.0,
            "grounded_rate": round(len([x for x in r_hit if x in set(c_hit)]) / len(r_hit), 3) if r_hit else 0.0,
            "cites": len(cites), "cites_valid_rate": round(valid / len(cites), 3) if cites else 0.0,
            "deps": _check_deps(rag, it.get("command_dependencies") or []),
            "retrieval_ms": 0, "rag_ms": rag_ms, "direct_ms": direct_ms,
            "retrieval_rank": rank, "mrr": round(1.0 / rank, 3) if rank else 0.0,
            "has_gold": 1, "gold_file": gold_file,
        }


async def main_async(args, cfg):
    from app.service import RAGService
    data = json.loads(cfg.resolve("data/eval/topology_scenarios.json").read_text(encoding="utf-8"))
    items = data["items"]
    if args.ids:
        wanted = {x.strip() for x in args.ids.split(",") if x.strip()}
        items = [x for x in items if x["id"] in wanted]
    if args.count:
        items = items[: args.count]

    t0 = time.time()
    svc = RAGService.get()
    print(f"服务就绪 {time.time()-t0:.1f}s，题目 {len(items)}，并发 {args.concurrency}", flush=True)
    sem = asyncio.Semaphore(args.concurrency)
    tasks = [asyncio.create_task(run_one(svc, i, it, sem)) for i, it in enumerate(items, 1)]
    results = []
    for i, fut in enumerate(asyncio.as_completed(tasks), 1):
        idx, res = await fut
        results.append((idx, res))
        if i % 5 == 0 or i == len(items):
            print(f"进度 {i}/{len(items)}", flush=True)
    results.sort(key=lambda x: x[0])
    rs = [r for _, r in results]

    def agg(arr):
        n = len(arr) or 1
        pts = sum(x["points"] for x in arr)
        return {
            "题数": len(arr),
            "RAG 目标达成率": round(sum(x["rag_goal"] for x in arr) / n, 3),
            "直答 目标达成率": round(sum(x["direct_goal"] for x in arr) / n, 3),
            "RAG 约束满足率": round(sum(len(x["rag_hits"]) for x in arr) / pts, 3) if pts else 0.0,
            "直答 约束满足率": round(sum(len(x["direct_hits"]) for x in arr) / pts, 3) if pts else 0.0,
            "证据召回率": round(sum(x["evidence_cov"] for x in arr) / n, 3),
            "要点有据率": round(sum(x["grounded_rate"] for x in arr) / n, 3),
            "引用有效率": round(sum(x["cites_valid_rate"] for x in arr) / n, 3),
            "Hit@1": round(sum(1 for x in arr if x["retrieval_rank"] == 1) / n, 3),
            "Hit@3": round(sum(1 for x in arr if 1 <= x["retrieval_rank"] <= 3) / n, 3),
            "Hit@5": round(sum(1 for x in arr if 1 <= x["retrieval_rank"] <= 5) / n, 3),
            "MRR": round(sum(x["mrr"] for x in arr) / n, 3),
            "RAG 平均耗时ms": round(sum(x["rag_ms"] for x in arr) / n),
            "直答 平均耗时ms": round(sum(x["direct_ms"] for x in arr) / n),
        }

    out_dir = cfg.resolve("data/eval/results")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    summary = {
        "time": stamp, "count": len(rs),
        "weights": WEIGHTS,
        "overall": agg(rs),
        "by_type": {t: agg([x for x in rs if x["type"] == t]) for t in sorted({x["type"] for x in rs})},
        "by_topology": {t: agg([x for x in rs if x["topology_id"] == t]) for t in sorted({x["topology_id"] for x in rs})},
    }
    out_json = out_dir / f"topology_eval_{stamp}.json"
    out_json.write_text(json.dumps({"summary": summary, "items": rs}, ensure_ascii=False, indent=2), encoding="utf-8")

    # 人工评审表（合并已有评审分数）
    man_path = out_dir / "topology_manual_review.csv"
    old = {}
    if man_path.exists():
        try:
            with open(man_path, encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    old[row.get("id", "")] = row
        except Exception:
            old = {}
    cols = ["id", "type", "topology_id", "question", "rag_goal", "rag_constraint_rate",
            "direct_goal", "direct_constraint_rate", "rag_missing", "deps",
            "manual_topology_0_100", "manual_parameter_0_100", "manual_goal_0_100",
            "manual_evidence_0_100", "manual_goal_passed", "reviewer", "notes"]
    with open(man_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for x in rs:
            o = old.get(x["id"], {})
            w.writerow({
                "id": x["id"], "type": x["type"], "topology_id": x["topology_id"],
                "question": x["question"],
                "rag_goal": x["rag_goal"], "rag_constraint_rate": x["rag_constraint_rate"],
                "direct_goal": x["direct_goal"], "direct_constraint_rate": x["direct_constraint_rate"],
                "rag_missing": "；".join(x["rag_missing"]),
                "deps": json.dumps(x["deps"], ensure_ascii=False),
                "manual_topology_0_100": o.get("manual_topology_0_100", ""),
                "manual_parameter_0_100": o.get("manual_parameter_0_100", ""),
                "manual_goal_0_100": o.get("manual_goal_0_100", ""),
                "manual_evidence_0_100": o.get("manual_evidence_0_100", ""),
                "manual_goal_passed": o.get("manual_goal_passed", ""),
                "reviewer": o.get("reviewer", ""), "notes": o.get("notes", ""),
            })
    print(json.dumps(summary["overall"], ensure_ascii=False, indent=2))
    print("结果：", out_json)
    print("人工评审表：", man_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=0)
    ap.add_argument("--ids", default="")
    ap.add_argument("--concurrency", type=int, default=4)
    args = ap.parse_args()
    cfg = load_config()
    asyncio.run(main_async(args, cfg))


if __name__ == "__main__":
    main()
