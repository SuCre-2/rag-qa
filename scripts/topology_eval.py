"""拓扑场景题库评测：RAG vs 直答。

评测口径（三层）：
  1) 自动问答评测：自动要点全中率、约束要点满足率、依赖顺序三态（pass/fail/unknown）
  2) 场景综合评测：四维评分（拓扑理解/参数正确性/目标达成/解释与依据）与加权分
  3) 实际结果评测：按具体回答关联模拟器/实验记录，未验证记 pending，不计入成功率

用法：
    python scripts/topology_eval.py                 # 跑全部 60 题
    python scripts/topology_eval.py --count 5       # 只跑前 5 题（冒烟测试）
    python scripts/topology_eval.py --ids TOP-T01-01,TOP-T01-02
    python scripts/topology_eval.py --rescore data/eval/results/topology_eval_xxx.json  # 用新口径重算旧答案

输出：
    data/eval/results/topology_eval_<时间>.json   自动判分与逐题答案
    data/eval/results/topology_manual_review.csv  人工评审表（含四维人工列，保留已填写内容）
    data/eval/results/scenario_comprehensive_scores.csv  四维自动评分/加权明细
    data/eval/results/actual_result_verification.csv     回答级实际结果验证状态
    data/eval/results/three_layer_eval_report.json       三层评测汇总
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config
from app.scenario_scoring import (
    WEIGHTS, check_dependencies, dep_summary, score_four_dimensions,
    match_required_points, WEIGHTS as SCENARIO_WEIGHTS,
)

VQFILE = "data/eval/verification_records.json"


def _sha1(s: str) -> str:
    return hashlib.sha1((s or "").encode("utf-8")).hexdigest()[:16]


def _match_points(text: str, points: list[dict]) -> tuple[list[str], list[str]]:
    return match_required_points(text, points)


def _check_deps(text: str, deps: list[dict]) -> list[dict]:
    return check_dependencies(text, deps)


def _evaluate_answers(it: dict, rag: str, direct: str, metrics: dict | None = None) -> dict:
    """根据题目标注和两份回答计算自动指标、依赖状态与四维自动初评。"""
    metrics = metrics or {}
    pts = it.get("required_points", [])
    rag_dim = score_four_dimensions(
        rag, it, "rag",
        evidence_cov=metrics.get("evidence_cov", 0.0),
        grounded_rate=metrics.get("grounded_rate", 0.0),
        cites_valid_rate=metrics.get("cites_valid_rate", 0.0),
    )
    direct_dim = score_four_dimensions(direct, it, "direct")
    r_hit, r_miss = rag_dim["hits"], rag_dim["missing"]
    d_hit, d_miss = direct_dim["hits"], direct_dim["missing"]
    r_dsum = rag_dim["dep_summary"]
    d_dsum = direct_dim["dep_summary"]
    return {
        "id": it["id"], "type": it.get("type", ""), "topology_id": it.get("topology_id", ""),
        "question": it.get("question", ""), "gold_answer": it.get("gold_answer", ""),
        "rag_answer": rag, "direct_answer": direct,
        "points": len(pts),
        "rag_hits": r_hit, "rag_missing": r_miss,
        "direct_hits": d_hit, "direct_missing": d_miss,
        "rag_constraint_rate": round(len(r_hit) / len(pts), 3) if pts else 0.0,
        "direct_constraint_rate": round(len(d_hit) / len(pts), 3) if pts else 0.0,
        "rag_goal": rag_dim["auto_goal"], "direct_goal": direct_dim["auto_goal"],
        "rag_forbidden_hit": int(rag_dim["forbidden_hit"]),
        "direct_forbidden_hit": int(direct_dim["forbidden_hit"]),
        "rag_deps": rag_dim["dependencies"], "direct_deps": direct_dim["dependencies"],
        "rag_dep_summary": r_dsum, "direct_dep_summary": d_dsum,
        "deps": rag_dim["dependencies"],
        "rag_necessary_constraint_rate": rag_dim["necessary_constraint_rate"],
        "direct_necessary_constraint_rate": direct_dim["necessary_constraint_rate"],
        "evidence_cov": round(float(metrics.get("evidence_cov", 0.0)), 3),
        "grounded_rate": round(float(metrics.get("grounded_rate", 0.0)), 3),
        "cites": int(metrics.get("cites", 0)),
        "cites_valid_rate": round(float(metrics.get("cites_valid_rate", 0.0)), 3),
        "rag_dims": rag_dim["dimensions"],
        "direct_dims": direct_dim["dimensions"],
        "rag_weighted_score": rag_dim["weighted_score"],
        "direct_weighted_score": direct_dim["weighted_score"],
    }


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
        ctx = "\n".join(h.get("text", "") for h in hits)
        c_hit, _ = _match_points(ctx, pts)
        evidence_cov = round(len(c_hit) / len(pts), 3) if pts else 0.0
        # 先用与真实 evaluator 一致的口径计算有据率/引用率，再传入四维评分
        rag_hit_preview, _ = _match_points(rag, pts)
        grounded_rate = round(
            len([x for x in rag_hit_preview if x in set(c_hit)]) / len(rag_hit_preview), 3
        ) if rag_hit_preview else 0.0
        cites = [int(x) for x in __import__("re").findall(r"\[(\d{1,2})\]", rag)]
        valid = sum(1 for n in cites if 1 <= n <= len(hits))
        cites_valid_rate = round(valid / len(cites), 3) if cites else 0.0
        gold_file = f"{it.get('topology_id', '')}.md"
        rank = 0
        for idx, h in enumerate(hits, 1):
            if h.get("meta", {}).get("file", "") == gold_file:
                rank = idx
                break
        res = _evaluate_answers(it, rag, direct, {
            "evidence_cov": evidence_cov, "grounded_rate": grounded_rate,
            "cites": len(cites), "cites_valid_rate": cites_valid_rate,
        })
        res.update({
            "retrieval_ms": 0, "rag_ms": rag_ms, "direct_ms": direct_ms,
            "retrieval_rank": rank, "mrr": round(1.0 / rank, 3) if rank else 0.0,
            "has_gold": 1, "gold_file": gold_file,
        })
        return i, res


def _agg(arr: list[dict]) -> dict:
    n = len(arr) or 1
    pts = sum(x["points"] for x in arr)
    r_dep = [x.get("rag_dep_summary") or {} for x in arr]
    d_dep = [x.get("direct_dep_summary") or {} for x in arr]
    return {
        "题数": len(arr),
        "RAG 自动要点全中": sum(x["rag_goal"] for x in arr),
        "直答 自动要点全中": sum(x["direct_goal"] for x in arr),
        "RAG 自动要点全中率": round(sum(x["rag_goal"] for x in arr) / n, 3),
        "直答 自动要点全中率": round(sum(x["direct_goal"] for x in arr) / n, 3),
        "RAG 约束要点满足率": round(sum(len(x["rag_hits"]) for x in arr) / pts, 3) if pts else 0.0,
        "直答 约束要点满足率": round(sum(len(x["direct_hits"]) for x in arr) / pts, 3) if pts else 0.0,
        "RAG 必要约束满足率": round(sum(x.get("rag_necessary_constraint_rate", 0.0) for x in arr) / n, 3),
        "直答 必要约束满足率": round(sum(x.get("direct_necessary_constraint_rate", 0.0) for x in arr) / n, 3),
        "RAG 必要依赖通过": sum(int(d.get("pass", 0)) for d in r_dep),
        "RAG 必要依赖失败": sum(int(d.get("fail", 0)) for d in r_dep),
        "RAG 必要依赖无法判断": sum(int(d.get("unknown", 0)) for d in r_dep),
        "RAG 必要依赖失败题数": sum(1 for d in r_dep if int(d.get("fail", 0)) > 0),
        "直答 必要依赖通过": sum(int(d.get("pass", 0)) for d in d_dep),
        "直答 必要依赖失败": sum(int(d.get("fail", 0)) for d in d_dep),
        "直答 必要依赖无法判断": sum(int(d.get("unknown", 0)) for d in d_dep),
        "直答 必要依赖失败题数": sum(1 for d in d_dep if int(d.get("fail", 0)) > 0),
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


def _load_manual(path: Path) -> dict:
    old = {}
    if path.exists():
        try:
            with open(path, encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    old[row.get("id", "")] = row
        except Exception:
            old = {}
    return old


def _write_manual(path: Path, rs: list[dict], old: dict) -> None:
    cols = [
        "id", "type", "topology_id", "question",
        "rag_goal", "rag_constraint_rate", "direct_goal", "direct_constraint_rate",
        "rag_missing", "deps", "rag_dep_status", "direct_dep_status",
        "rag_necessary_constraint_rate", "direct_necessary_constraint_rate",
        "auto_weighted_rag", "auto_weighted_direct",
        "manual_topology_0_100", "manual_parameter_0_100", "manual_goal_0_100",
        "manual_evidence_0_100", "manual_goal_passed", "reviewer", "notes",
    ]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for x in rs:
            o = old.get(x["id"], {})
            rds, dds = x.get("rag_dep_summary") or {}, x.get("direct_dep_summary") or {}
            w.writerow({
                "id": x["id"], "type": x["type"], "topology_id": x["topology_id"],
                "question": x["question"],
                "rag_goal": x["rag_goal"], "rag_constraint_rate": x["rag_constraint_rate"],
                "direct_goal": x["direct_goal"], "direct_constraint_rate": x["direct_constraint_rate"],
                "rag_missing": "；".join(x["rag_missing"]),
                "deps": json.dumps(x["rag_deps"], ensure_ascii=False),
                "rag_dep_status": json.dumps(rds, ensure_ascii=False),
                "direct_dep_status": json.dumps(dds, ensure_ascii=False),
                "rag_necessary_constraint_rate": x.get("rag_necessary_constraint_rate", ""),
                "direct_necessary_constraint_rate": x.get("direct_necessary_constraint_rate", ""),
                "auto_weighted_rag": x.get("rag_weighted_score", ""),
                "auto_weighted_direct": x.get("direct_weighted_score", ""),
                **{c: o.get(c, "") for c in cols if c.startswith("manual_") or c in ("reviewer", "notes")},
            })


def _write_three_layer_reports(out_dir: Path, rs: list[dict], scenario_data: dict,
                               manual_map: dict, cfg=None) -> dict:
    """生成场景综合评测四维表与回答级实际结果验证表。"""
    scen_map = {it["id"]: it for it in scenario_data.get("items", [])}
    # 读取验证记录
    vpath = Path(cfg.resolve(VQFILE)) if cfg else Path(VQFILE)
    vdata = {"reference_solution": [], "answer_verifications": [], "policy": {}}
    if vpath.exists():
        vdata = json.loads(vpath.read_text(encoding="utf-8"))
    ref_by_item = {x["item_id"]: x for x in vdata.get("reference_solution", [])}
    ans_verif = {}
    for rec in vdata.get("answer_verifications", []):
        key = (rec.get("item_id"), rec.get("group"), rec.get("answer_sha1"))
        ans_verif[key] = rec

    comp_rows = []
    actual_rows = []
    comp_agg = {"RAG": [], "direct": []}
    actual_agg = {"RAG": [], "direct": []}

    for it in rs:
        sid = it["id"]
        scen = scen_map.get(sid, {})
        deps_ctx_rag = it.get("rag_dep_summary") or {}
        for group, ans_key, dims_key, weighted_key in [
            ("RAG", "rag_answer", "rag_dims", "rag_weighted_score"),
            ("direct", "direct_answer", "direct_dims", "direct_weighted_score"),
        ]:
            ans = it.get(ans_key, "")
            sha = _sha1(ans)
            vrec = ans_verif.get((sid, group, sha))
            # 如果人工表有评审分数，仅用于 RAG 侧的四维覆盖（直答保持自动同口径）
            manual = manual_map.get(sid, {}) if group == "RAG" else None
            prof = score_four_dimensions(
                ans, scen, "rag" if group == "RAG" else "direct",
                evidence_cov=it.get("evidence_cov", 0.0) if group == "RAG" else 0.0,
                grounded_rate=it.get("grounded_rate", 0.0) if group == "RAG" else 0.0,
                cites_valid_rate=it.get("cites_valid_rate", 0.0) if group == "RAG" else 0.0,
                verification=vrec, manual=manual,
            )
            auto_goal = it.get("rag_goal" if group == "RAG" else "direct_goal", 0)
            dsum = prof["dep_summary"]
            scores = prof["dimensions"]
            srcs = prof["dimension_sources"]
            comp_rows.append({
                "id": sid, "topology_id": it.get("topology_id", ""), "type": it.get("type", ""),
                "group": group,
                "auto_point_full_hit": auto_goal,
                "point_coverage": prof["point_coverage"],
                "necessary_constraint_rate": prof["necessary_constraint_rate"],
                "dep_total": dsum["total"], "dep_pass": dsum["pass"],
                "dep_fail": dsum["fail"], "dep_unknown": dsum["unknown"],
                "dim_topology": scores["拓扑理解"],
                "dim_parameter": scores["参数正确性"],
                "dim_goal": scores["目标达成"],
                "dim_evidence": scores["解释与依据"],
                "dim_goal_source": srcs["目标达成"],
                "weighted_score": prof["weighted_score"],
                "weighted_formula": prof["weighted_formula"],
                "verification_status": (vrec or {}).get("status", "pending"),
                "answer_sha1": sha,
            })
            comp_agg[group].append(prof["weighted_score"])
            status = (vrec or {}).get("status", "pending")
            actual_rows.append({
                "id": sid, "topology_id": it.get("topology_id", ""), "group": group,
                "answer_sha1": sha, "answer_chars": len(ans or ""),
                "reference_solution_status": (ref_by_item.get(sid) or {}).get("status", "pending"),
                "reference_evidence": (ref_by_item.get(sid) or {}).get("evidence", ""),
                "verification_status": status,
                "evidence": (vrec or {}).get("evidence", ""),
                "reviewer": (vrec or {}).get("reviewer", ""),
                "notes": (vrec or {}).get("notes", ""),
            })
            actual_agg[group].append(status)

    # 写四维评分明细
    comp_csv = out_dir / "scenario_comprehensive_scores.csv"
    comp_cols = list(comp_rows[0].keys()) if comp_rows else ["id"]
    with open(comp_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=comp_cols)
        w.writeheader(); w.writerows(comp_rows)

    # 写实际结果验证表
    act_csv = out_dir / "actual_result_verification.csv"
    act_cols = list(actual_rows[0].keys()) if actual_rows else ["id"]
    with open(act_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=act_cols)
        w.writeheader(); w.writerows(actual_rows)

    def _actual_summary(statuses):
        total = len(statuses)
        c = {s: statuses.count(s) for s in ("pass", "fail", "partial", "pending")}
        verified = c["pass"] + c["fail"] + c["partial"]
        return {
            "总题数": total,
            "已验证": verified,
            "通过": c["pass"],
            "失败": c["fail"],
            "部分通过": c["partial"],
            "待验证": c["pending"],
            "验证覆盖率": round(verified / total, 3) if total else 0.0,
            "经验证目标达成率": round(c["pass"] / verified, 3) if verified else None,
            "待验证不计入成功率": True,
        }

    ref = vdata.get("reference_solution", [])
    ref_statuses = [x.get("status", "pending") for x in ref]
    ref_topo = sorted({x.get("topology_id") for x in ref if x.get("topology_id")})
    ref_summary = {
        "参考方案验证记录数": len(ref),
        "通过": ref_statuses.count("pass"),
        "失败": ref_statuses.count("fail"),
        "部分通过": ref_statuses.count("partial"),
        "待验证": ref_statuses.count("pending"),
        "覆盖拓扑": ref_topo,
        "拓扑覆盖率": round(len(ref_topo) / 12, 3),
        "说明": "reference_solution 只证明参考方案在模拟器/设备中有效，不等同于 RAG 或直答生成答案有效。",
    }

    n = len(comp_agg["RAG"]) or 1
    report = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(rs),
        "layer1_auto_qa": {
            "overall": _agg(rs),
            "metric_note": "自动要点全中率 = required_points 全中 + 未触发 forbidden + required 依赖无 fail；不等同于实际方案生效率。",
        },
        "layer2_scenario_comprehensive": {
            "weights": WEIGHTS,
            "weight_source": scenario_data.get("weight_source", "建议值，待指导教师/专业评审确认"),
            "score_source_note": "未人工评分时采用自动初评分：拓扑/参数按场景标注要点，目标达成在无回答级实验记录时为自动代理，解释与依据按要点覆盖+检索依据；人工填写的四维分优先。",
            "RAG 平均加权分": round(sum(comp_agg["RAG"]) / n, 2),
            "直答 平均加权分": round(sum(comp_agg["direct"]) / n, 2),
            "RAG 必要约束满足率": round(sum(x.get("rag_necessary_constraint_rate", 0.0) for x in rs) / n, 3),
            "直答 必要约束满足率": round(sum(x.get("direct_necessary_constraint_rate", 0.0) for x in rs) / n, 3),
            "明细文件": str(comp_csv.name),
        },
        "layer3_actual_result": {
            "policy": vdata.get("policy", {}),
            "RAG": _actual_summary(actual_agg["RAG"]),
            "direct": _actual_summary(actual_agg["direct"]),
            "reference_solution": ref_summary,
            "明细文件": str(act_csv.name),
        },
    }
    rep_path = out_dir / "three_layer_eval_report.json"
    rep_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


async def main_async(args, cfg):
    data = json.loads(cfg.resolve("data/eval/topology_scenarios.json").read_text(encoding="utf-8"))
    items = data["items"]
    if args.ids:
        wanted = {x.strip() for x in args.ids.split(",") if x.strip()}
        items = [x for x in items if x["id"] in wanted]
    if args.count:
        items = items[: args.count]

    out_dir = cfg.resolve("data/eval/results")
    out_dir.mkdir(parents=True, exist_ok=True)
    man_path = out_dir / "topology_manual_review.csv"
    old_manual = _load_manual(man_path)

    if args.rescore:
        src = Path(args.rescore)
        if not src.is_absolute():
            src = cfg.resolve(args.rescore)
        old = json.loads(src.read_text(encoding="utf-8"))
        scen_map = {x["id"]: x for x in data["items"]}
        rs = []
        for x in old.get("items", []):
            scen = scen_map.get(x["id"])
            if not scen:
                continue
            m = {
                "evidence_cov": x.get("evidence_cov", 0.0),
                "grounded_rate": x.get("grounded_rate", 0.0),
                "cites": x.get("cites", 0),
                "cites_valid_rate": x.get("cites_valid_rate", 0.0),
            }
            res = _evaluate_answers(scen, x.get("rag_answer", ""), x.get("direct_answer", ""), m)
            for k in ("retrieval_ms", "rag_ms", "direct_ms", "retrieval_rank", "mrr", "has_gold", "gold_file"):
                res[k] = x.get(k, 0 if k != "gold_file" else f"{scen.get('topology_id','')}.md")
            rs.append(res)
    else:
        from app.service import RAGService
        t0 = time.time()
        svc = RAGService.get()
        print(f"服务就绪 {time.time()-t0:.1f}s，题目 {len(items)}，并发 {args.concurrency}", flush=True)
        sem = asyncio.Semaphore(args.concurrency)
        tasks = [asyncio.create_task(run_one(svc, i, it, sem)) for i, it in enumerate(items, 1)]
        pairs = []
        for i, fut in enumerate(asyncio.as_completed(tasks), 1):
            idx, res = await fut
            pairs.append((idx, res))
            if i % 5 == 0 or i == len(items):
                print(f"进度 {i}/{len(items)}", flush=True)
        pairs.sort(key=lambda x: x[0])
        rs = [r for _, r in pairs]

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    summary = {
        "time": stamp, "count": len(rs),
        "weights": WEIGHTS,
        "overall": _agg(rs),
        "by_type": {t: _agg([x for x in rs if x["type"] == t]) for t in sorted({x["type"] for x in rs})},
        "by_topology": {t: _agg([x for x in rs if x["topology_id"] == t]) for t in sorted({x["topology_id"] for x in rs})},
    }
    out_json = out_dir / (f"topology_eval_rescored_{stamp}.json" if args.rescore else f"topology_eval_{stamp}.json")
    out_json.write_text(json.dumps({"summary": summary, "items": rs}, ensure_ascii=False, indent=2), encoding="utf-8")

    _write_manual(man_path, rs, old_manual)
    report = _write_three_layer_reports(out_dir, rs, data, old_manual, cfg)
    print(json.dumps(summary["overall"], ensure_ascii=False, indent=2))
    print("结果：", out_json)
    print("人工评审表：", man_path)
    print("三层报告：", out_dir / "three_layer_eval_report.json")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=0)
    ap.add_argument("--ids", default="")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--rescore", default="", help="读取已有结果 JSON 并用新口径重算（不调用模型）")
    args = ap.parse_args()
    cfg = load_config()
    asyncio.run(main_async(args, cfg))


if __name__ == "__main__":
    main()
