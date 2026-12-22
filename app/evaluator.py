"""随机抽题评测：对题库中的题目分别跑 RAG 与直答，计算指标并流式输出。

指标口径：
  * 要点覆盖率：must_have 中的每个要点（用 | 分隔同义写法）命中任一即得分
  * 自动要点全中：所有要点都命中、未触发 forbidden 且 required 依赖无 fail（unknown 单独统计）
  * 证据召回率：must_have 要点出现在 top-k 检索片段中的比例（衡量检索环节）
  * 要点有据率：RAG 答对的要点中，能在检索片段里找到依据的比例（衡量生成是否扎根资料）
  * 引用有效率：RAG 答案 [n] 角标中，编号落在实际检索结果范围内的比例
  * 胜/平/负：逐题比较 RAG 与直答的（全中, 覆盖率）得分
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import random
import re
import time
import unicodedata
from collections import defaultdict
from pathlib import Path

from .config import Config
from .scenario_scoring import check_dependencies, dep_summary, norm as _score_norm

QFILE = "data/eval/questions_v2.csv"
QTOPO = "data/eval/topology_scenarios.json"


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = s.replace("—", "-").replace("–", "-").replace("‐", "-").replace("‑", "-")
    # 判分不受 Markdown 强调/行内代码标记影响（如 **5** 与 5 等价）
    s = s.replace("**", "").replace("*", "").replace("`", "")
    for ch in ("“", "”", "‘", "’", "\"", "'"):
        s = s.replace(ch, "")
    return re.sub(r"\s+", " ", s)


def _match_groups(text: str, keys: list[str]) -> tuple[list[str], list[str]]:
    """返回 (命中要点列表, 缺失要点列表)，每个要点取同义组第一个写法作展示名。"""
    a = _norm(text)
    hits, missing = [], []
    for k in keys:
        alts = [x for x in k.split("|") if x.strip()]
        if not alts:
            continue
        if any(_norm(x) in a for x in alts):
            hits.append(alts[0])
        else:
            missing.append(alts[0])
    return hits, missing


def score_answer(answer: str, keys: list[str]) -> tuple[float, bool]:
    groups = [k for k in keys if k.split("|")]
    if not groups:
        return 1.0, True
    hits, _ = _match_groups(answer, groups)
    hit = len(hits)
    return hit / len(groups), hit == len(groups)


def load_questions(cfg: Config, bank: str = "base") -> list[dict]:
    """加载题库：base=知识问答 60 题；topology=拓扑场景 60 题（约束点自动判分 + 人工评审表）。"""
    if bank == "topology":
        data = json.loads(cfg.resolve(QTOPO).read_text(encoding="utf-8"))
        rows: list[dict] = []
        for it in data.get("items", []):
            groups = []
            for rp in it.get("required_points", []):
                alts = [str(x).strip() for x in rp.get("alternatives", []) if str(x).strip()]
                if alts:
                    groups.append("|".join(alts))
            rows.append({
                "id": it.get("id", ""),
                "type": it.get("type", ""),
                "class": it.get("topology_id", ""),
                "question": it.get("question", ""),
                "gold_answer": it.get("gold_answer", ""),
                "must_have": ";".join(groups),
                "gold_file": f"{it.get('topology_id', '')}.md",
                "deps": it.get("command_dependencies") or [],
                "forbidden": it.get("forbidden") or [],
                "initial_state": it.get("initial_state", ""),
                "goal": it.get("goal", ""),
                "constraints": it.get("constraints") or [],
                "verification": it.get("verification", ""),
            })
        return rows
    path = cfg.resolve(QFILE)
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _pick(rows: list[dict], count: int, sampling: str, rnd: random.Random) -> list[dict]:
    """抽样：random=纯随机；stratified=按题型分层均匀覆盖；targeted=只抽语料独有/版本差异题并按题型分层。"""
    if sampling == "targeted":
        rows = [r for r in rows if r.get("class") in ("独有", "版本", "场景")] or rows
    n = min(count, len(rows))
    if sampling in ("stratified", "targeted"):
        strata: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            strata[r["type"]].append(r)
        for v in strata.values():
            rnd.shuffle(v)
        keys = sorted(strata)
        picked = []
        while len(picked) < n:
            progressed = False
            for k in keys:
                if strata[k] and len(picked) < n:
                    picked.append(strata[k].pop())
                    progressed = True
            if not progressed:
                break
        return picked
    return rnd.sample(rows, n)


def _summarize(items: list[dict], key: str | None = None) -> dict:
    groups: dict[str, list[dict]] = defaultdict(list)
    for it in items:
        groups[it[key] if key else "总体"].append(it)
    out = {}
    for g, arr in groups.items():
        n = len(arr)
        points = sum(x["points"] for x in arr)
        rag_hit = sum(x["rag_hit"] for x in arr)
        dir_hit = sum(x["direct_hit"] for x in arr)
        cites = sum(x["cites"] for x in arr)
        valid_cites = sum(x["cites_valid"] for x in arr)
        def _dep_tot(prefix, field):
            ds = [x.get(field) or {} for x in arr]
            return {
                prefix + " 必要依赖通过": sum(int(d.get("pass", 0)) for d in ds),
                prefix + " 必要依赖失败": sum(int(d.get("fail", 0)) for d in ds),
                prefix + " 必要依赖无法判断": sum(int(d.get("unknown", 0)) for d in ds),
                prefix + " 必要依赖失败题数": sum(1 for d in ds if int(d.get("fail", 0)) > 0),
            }
        dep_stats = {}
        dep_stats.update(_dep_tot("RAG", "rag_dep_summary"))
        dep_stats.update(_dep_tot("直答", "direct_dep_summary"))
        out[g] = {
            "题数": n,
            "RAG 全中": sum(1 for x in arr if x["rag_all"]),
            "直答 全中": sum(1 for x in arr if x["direct_all"]),
            "RAG 全中率": round(sum(1 for x in arr if x["rag_all"]) / n, 3),
            "直答 全中率": round(sum(1 for x in arr if x["direct_all"]) / n, 3),
            "RAG 自动要点全中率": round(sum(1 for x in arr if x["rag_all"]) / n, 3),
            "直答 自动要点全中率": round(sum(1 for x in arr if x["direct_all"]) / n, 3),
            "约束满足率": round(rag_hit / points, 3) if points else 0.0,
            "直答约束满足率": round(dir_hit / points, 3) if points else 0.0,
            "要点总数": points,
            "RAG 要点命中": rag_hit,
            "直答 要点命中": dir_hit,
            "RAG 覆盖率": round(rag_hit / points, 3) if points else 0.0,
            "直答 覆盖率": round(dir_hit / points, 3) if points else 0.0,
            "RAG 必要约束满足率": round(sum(x.get("rag_necessary_constraint_rate", 0.0) for x in arr) / n, 3),
            "直答 必要约束满足率": round(sum(x.get("direct_necessary_constraint_rate", 0.0) for x in arr) / n, 3),
            "RAG 胜": sum(1 for x in arr if x["win"] == 1),
            "平": sum(1 for x in arr if x["win"] == 0),
            "直答 胜": sum(1 for x in arr if x["win"] == -1),
            "净胜": sum(x["win"] for x in arr),
            "证据召回率": round(sum(x["evidence_cov"] for x in arr) / n, 3),
            "要点有据率": round(sum(x["grounded_rate"] for x in arr) / n, 3),
            "引用有效率": round(valid_cites / cites, 3) if cites else 0.0,
            "RAG 平均引用": round(cites / n, 1),
            "RAG 平均耗时ms": round(sum(x["rag_ms"] for x in arr) / n),
            "RAG 平均检索ms": round(sum(x["retrieval_ms"] for x in arr) / n),
            "RAG 平均生成ms": round(sum(x["rag_gen_ms"] for x in arr) / n),
            "直答 平均耗时ms": round(sum(x["direct_ms"] for x in arr) / n),
            "Hit@1": round(sum(x.get("hit@1", 0) for x in arr) / n, 3),
            "Hit@3": round(sum(x.get("hit@3", 0) for x in arr) / n, 3),
            "Hit@5": round(sum(x.get("hit@5", 0) for x in arr) / n, 3),
            "MRR": round(sum(x.get("mrr", 0.0) for x in arr) / n, 3),
            **dep_stats,
        }
    return out


def _answer_sha1(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


def _load_eval_records(cfg: Config):
    """读取人工评审表与验证登记表（缺失时返回空映射，不影响评测运行）。"""
    manual = {}
    mp = cfg.resolve("data/eval/results/topology_manual_review.csv")
    try:
        if mp.exists():
            with open(mp, encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    if row.get("id"):
                        manual[row["id"]] = row
    except Exception:
        manual = {}
    ref = {}
    ans = {}
    vp = cfg.resolve("data/eval/verification_records.json")
    try:
        if vp.exists():
            data = json.loads(vp.read_text(encoding="utf-8"))
            for rec in data.get("reference_solution", []):
                if rec.get("item_id"):
                    ref[rec["item_id"]] = rec
            for rec in data.get("answer_verifications", []):
                ans[(rec.get("item_id"), rec.get("group"), rec.get("answer_sha1"))] = rec
    except Exception:
        pass
    return manual, ref, ans


async def run_eval(cfg: Config, svc, count: int = 5, qtype: str = "all",
                   qclass: str = "all", seed: int | None = None,
                   sampling: str = "stratified", bank: str = "base"):
    """异步生成器：start → item... → summary"""
    rows = load_questions(cfg, bank)
    if qtype and qtype != "all":
        rows = [r for r in rows if r["type"] == qtype]
    if qclass and qclass != "all":
        rows = [r for r in rows if r["class"] == qclass]
    if not rows:
        yield {"type": "error", "message": "没有符合条件的题目"}
        return
    rnd = random.Random(seed) if seed is not None else random.Random()
    picked = _pick(rows, count, sampling, rnd)
    manual_map, ref_map, answer_verif_map = _load_eval_records(cfg)

    yield {"type": "start", "total": len(picked), "available": len(rows),
           "sampling": sampling, "bank": bank}

    concurrency = max(1, int(cfg.get_path("eval.concurrency", 4)))
    sem = asyncio.Semaphore(concurrency)

    async def run_one(i: int, r: dict):
        question = r["question"]
        keys = [k.strip() for k in r.get("must_have", "").split(";") if k.strip()]
        n_points = len([k for k in keys if k.split("|")])

        async def run_rag():
            t0 = time.perf_counter()
            hits = await asyncio.to_thread(svc.retrieve_cached, question, 5, None)
            retr_ms = round((time.perf_counter() - t0) * 1000)
            tg = time.perf_counter()
            text = ""
            try:
                async for d in svc.generator.astream(question, hits, True, None, None):
                    text += d
            except Exception as e:
                text += f"[生成失败] {e}"
            return text, hits, retr_ms, round((time.perf_counter() - tg) * 1000)

        async def run_direct():
            t1 = time.perf_counter()
            text = ""
            try:
                async for d in svc.generator.astream(question, [], False, None, None):
                    text += d
            except Exception as e:
                text += f"[生成失败] {e}"
            return text, round((time.perf_counter() - t1) * 1000)

        # 同一题的 RAG 与直答并行；不同题之间按 eval.concurrency 并发
        a_task = asyncio.create_task(run_rag())
        b_task = asyncio.create_task(run_direct())
        a_text, hits, retr_ms, rag_gen_ms = await a_task
        b_text, direct_ms = await b_task
        rag_ms = retr_ms + rag_gen_ms

        context = "\n".join(h.get("text", "") for h in hits)
        gold_files = [f.strip() for f in (r.get("gold_file") or "").split(";") if f.strip()]
        retrieval_rank = 0
        if gold_files:
            for idx, h in enumerate(hits, 1):
                if h.get("meta", {}).get("file", "") in gold_files:
                    retrieval_rank = idx
                    break
        a_hits, a_miss = _match_groups(a_text, keys)
        b_hits, b_miss = _match_groups(b_text, keys)
        ctx_hits, _ = _match_groups(context, keys)
        a_cov = len(a_hits) / n_points if n_points else 1.0
        b_cov = len(b_hits) / n_points if n_points else 1.0
        forbidden = r.get("forbidden") or []
        a_forbidden = any(_score_norm(x) in _score_norm(a_text) for x in forbidden)
        b_forbidden = any(_score_norm(x) in _score_norm(b_text) for x in forbidden)
        a_deps = check_dependencies(a_text, r.get("deps") or [])
        b_deps = check_dependencies(b_text, r.get("deps") or [])
        a_dsum = dep_summary(a_deps)
        b_dsum = dep_summary(b_deps)
        a_all = bool(n_points) and len(a_hits) == n_points and not a_forbidden and a_dsum["fail"] == 0
        b_all = bool(n_points) and len(b_hits) == n_points and not b_forbidden and b_dsum["fail"] == 0
        if not n_points:
            a_all = b_all = True

        evidence_cov = len(ctx_hits) / n_points if n_points else 1.0
        grounded_hits = [k for k in a_hits if k in set(ctx_hits)]
        grounded_rate = (len(grounded_hits) / len(a_hits)) if a_hits else 0.0

        cite_nums = [int(x) for x in re.findall(r"\[(\d{1,2})\]", a_text)]
        cites = len(cite_nums)
        valid_cites = sum(1 for n in cite_nums if 1 <= n <= len(hits))
        cites_valid_rate = (valid_cites / cites) if cites else 0.0

        if (a_all, a_cov) > (b_all, b_cov):
            win = 1
        elif (a_all, a_cov) < (b_all, b_cov):
            win = -1
        else:
            win = 0

        req_dep_total = sum(1 for d in (r.get("deps") or []) if d.get("required", True))
        a_nec = (len(a_hits) + a_dsum["pass"]) / (n_points + req_dep_total) if (n_points + req_dep_total) else 0.0
        b_nec = (len(b_hits) + b_dsum["pass"]) / (n_points + req_dep_total) if (n_points + req_dep_total) else 0.0
        is_topo = bank == "topology"
        mr_row = manual_map.get(r.get("id", ""), {}) if is_topo else {}
        manual_fields = [mr_row.get(k, "") for k in (
            "manual_topology_0_100", "manual_parameter_0_100",
            "manual_goal_0_100", "manual_evidence_0_100", "manual_goal_passed",
        )]
        manual_reviewed = any(str(x or "").strip() for x in manual_fields)
        ref_rec = ref_map.get(r.get("id", "")) if is_topo else None
        rag_rec = answer_verif_map.get((r.get("id", ""), "RAG", _answer_sha1(a_text))) if is_topo else None
        direct_rec = answer_verif_map.get((r.get("id", ""), "direct", _answer_sha1(b_text))) if is_topo else None

        def _vpack(rec):
            if not rec:
                return {"status": "pending", "platform": "", "evidence": "", "reviewer": "", "notes": ""}
            return {
                "status": rec.get("status", "pending"),
                "platform": rec.get("platform", ""),
                "evidence": rec.get("evidence", ""),
                "reviewer": rec.get("reviewer", ""),
                "notes": rec.get("notes", ""),
            }

        item = {
            "id": r.get("id", ""), "type": r.get("type", ""), "class": r.get("class", ""),
            "question": question,
            "gold_answer": r.get("gold_answer", ""),
            "must_have": r.get("must_have", ""),
            "points": n_points,
            "rag_cov": round(a_cov, 2), "rag_all": int(a_all),
            "direct_cov": round(b_cov, 2), "direct_all": int(b_all),
            "rag_hit": len(a_hits), "direct_hit": len(b_hits),
            "rag_answer": a_text, "direct_answer": b_text,
            "rag_hits": a_hits, "direct_hits": b_hits,
            "rag_missing": "；".join(a_miss), "direct_missing": "；".join(b_miss),
            "rag_missing_list": a_miss, "direct_missing_list": b_miss,
            "rag_deps": a_deps, "direct_deps": b_deps,
            "rag_dep_summary": a_dsum, "direct_dep_summary": b_dsum,
            "rag_necessary_constraint_rate": round(a_nec, 3),
            "direct_necessary_constraint_rate": round(b_nec, 3),
            "rag_forbidden_hit": int(a_forbidden), "direct_forbidden_hit": int(b_forbidden),
            "question_meta": {
                "topology_id": r.get("class", "") if is_topo else "",
                "initial_state": r.get("initial_state", ""),
                "goal": r.get("goal", ""),
                "constraints": r.get("constraints") or [],
                "verification_note": r.get("verification", ""),
            } if is_topo else {},
            "manual_review": {
                "reviewed": manual_reviewed,
                "topology_0_100": mr_row.get("manual_topology_0_100", ""),
                "parameter_0_100": mr_row.get("manual_parameter_0_100", ""),
                "goal_0_100": mr_row.get("manual_goal_0_100", ""),
                "evidence_0_100": mr_row.get("manual_evidence_0_100", ""),
                "goal_passed": mr_row.get("manual_goal_passed", ""),
                "reviewer": mr_row.get("reviewer", ""),
                "notes": mr_row.get("notes", ""),
            } if is_topo else {},
            "reference_verification": _vpack(ref_rec) if is_topo else {},
            "rag_verification": _vpack(rag_rec) if is_topo else {},
            "direct_verification": _vpack(direct_rec) if is_topo else {},
            "evidence_cov": round(evidence_cov, 3),
            "grounded_rate": round(grounded_rate, 3),
            "cites": cites, "cites_valid": valid_cites,
            "cites_valid_rate": round(cites_valid_rate, 3),
            "win": win,
            "retrieval_ms": retr_ms,
            "rag_gen_ms": rag_gen_ms,
            "rag_ms": rag_ms, "direct_ms": direct_ms,
            "rag_sources": len(hits),
            "gold_file": r.get("gold_file", ""),
            "has_gold": int(bool(gold_files)),
            "retrieval_rank": retrieval_rank,
            "hit@1": int(retrieval_rank == 1),
            "hit@3": int(1 <= retrieval_rank <= 3),
            "hit@5": int(1 <= retrieval_rank <= 5),
            "mrr": round(1.0 / retrieval_rank, 3) if retrieval_rank else 0.0,
        }
        return i, item

    async def guarded(i: int, r: dict):
        async with sem:
            return await run_one(i, r)

    tasks = [asyncio.create_task(guarded(i, r)) for i, r in enumerate(picked, 1)]
    items = []
    received = 0
    for fut in asyncio.as_completed(tasks):
        i, item = await fut
        items.append(item)
        received += 1
        yield {"type": "item", "index": i, "total": len(picked),
               "done": received, "data": item}

    summary = {
        "total": len(items),
        "sampling": sampling,
        "bank": bank,
        "overall": _summarize(items),
        "by_type": _summarize(items, "type"),
        "by_class": _summarize(items, "class"),
    }
    if bank == "topology":
        summary["by_topology"] = summary["by_class"]
        n_items = len(items) or 1
        manual_reviewed = sum(1 for x in items if (x.get("manual_review") or {}).get("reviewed"))
        rag_ver = sum(1 for x in items if (x.get("rag_verification") or {}).get("status") in ("pass", "partial", "fail"))
        dir_ver = sum(1 for x in items if (x.get("direct_verification") or {}).get("status") in ("pass", "partial", "fail"))
        ref_ver = sum(1 for x in items if (x.get("reference_verification") or {}).get("status") in ("pass", "partial", "fail"))
        summary["coverage"] = {
            "人工评审已评题数": manual_reviewed,
            "人工评审覆盖率": round(manual_reviewed / n_items, 3),
            "RAG 回答已验证题数": rag_ver,
            "RAG 回答验证覆盖率": round(rag_ver / n_items, 3),
            "直答回答已验证题数": dir_ver,
            "直答回答验证覆盖率": round(dir_ver / n_items, 3),
            "参考方案已验证题数": ref_ver,
            "参考方案验证覆盖率": round(ref_ver / n_items, 3),
        }
    yield {"type": "summary", **summary}
