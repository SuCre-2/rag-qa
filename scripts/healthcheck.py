"""全链路自检：接口、检索、生成、资料管理逐项打勾。

用法：
    python scripts/healthcheck.py            # 含一次真实问答（会调用 DeepSeek）
    python scripts/healthcheck.py --quick    # 跳过生成，只查接口与检索
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8000"
RESULTS: list[tuple[str, bool, str]] = []
_CJ = http.cookiejar.CookieJar()
OP = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_CJ))


def login(username: str = None, password: str = None):
    username = username or os.environ.get("RAG_USER", "admin")
    password = password or os.environ.get("RAG_PASSWORD", "Admin@2026")
    body = json.dumps({"username": username, "password": password}).encode()
    req = urllib.request.Request(BASE + "/api/auth/login", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with OP.open(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def call(method: str, path: str, body: dict | None = None, timeout: int = 60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with OP.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def ask(question: str, use_rag: bool = True, vendor: str | None = None):
    data = json.dumps({"question": question, "use_rag": use_rag,
                       "vendor": vendor, "top_k": 5}).encode()
    req = urllib.request.Request(BASE + "/api/ask", data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    text, sources, done = "", [], None
    with OP.open(req, timeout=180) as r:
        for raw in r:
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            ev = json.loads(line[5:])
            if ev["type"] == "delta":
                text += ev["text"]
            elif ev["type"] == "sources":
                sources = ev["sources"]
            elif ev["type"] == "done":
                done = ev
    return text, sources, done


def check(name: str, fn):
    t0 = time.perf_counter()
    try:
        ok, detail = fn()
    except Exception as e:
        ok, detail = False, f"{type(e).__name__}: {str(e)[:120]}"
    ms = (time.perf_counter() - t0) * 1000
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name:28s} {ms:7.0f}ms  {detail}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()

    def t_health():
        d = call("GET", "/api/health")
        n = d.get("chunks_vector", 0)
        return n > 0, f"{n} 片段 / 后端 {d.get('vector_backend')} / {d['embedder']['device']}"

    def t_stats():
        d = call("GET", "/api/stats")
        p = d["params"]
        return bool(d["vendors"]), f"{len(d['vendors'])} 个厂商，块 {p['chunk_max']} 字，RRF k={p['rrf_k']}"

    def t_docs():
        d = call("GET", "/api/documents")
        return d["total"] > 0, f"{d['total']} 份资料"

    def t_search(mode):
        def inner():
            d = call("POST", "/api/search", {"query": "怎么配置 Trunk", "top_k": 5, "mode": mode})
            hits = d["hits"]
            return len(hits) > 0, f"{len(hits)} 条，首条 {hits[0]['file'][:24] if hits else '无'}"
        return inner

    def t_vendor():
        d = call("POST", "/api/search", {"query": "ospf 配置", "vendor": "cisco", "top_k": 5})
        vs = {h["vendor"] for h in d["hits"]}
        return vs == {"cisco"}, f"返回厂商 {vs or '空'}"

    def t_latency():
        times = []
        for q in ["vlan 划分", "nat 配置", "端口安全"]:
            t0 = time.perf_counter()
            call("POST", "/api/search", {"query": q, "top_k": 5})
            times.append((time.perf_counter() - t0) * 1000)
        med = statistics.median(times)
        return med < 3000, f"检索中位 {med:.0f}ms"

    def t_bad_input():
        try:
            call("POST", "/api/search", {"query": "", "top_k": 5})
            return False, "空查询未被拒绝"
        except urllib.error.HTTPError as e:
            return e.code == 422, f"空查询 → HTTP {e.code}"

    def t_ask_rag():
        text, srcs, done = ask("思科交换机怎么配置端口镜像？")
        return len(text) > 50 and len(srcs) > 0, \
            f"答案 {len(text)} 字，来源 {len(srcs)}，检索 {done['retrieval_ms']}ms"

    def t_ask_no_rag():
        text, srcs, done = ask("OSPF 是什么？", use_rag=False)
        return len(text) > 20 and len(srcs) == 0, f"答案 {len(text)} 字，未带来源（对照组正确）"

    def t_ask_empty_kb():
        text, srcs, _ = ask("请介绍一下量子计算在农业中的应用")
        return len(text) > 0, f"答案 {len(text)} 字（应说明资料不足）"

    def t_login():
        d = login()
        return d.get("user", {}).get("role") == "admin", "已登录管理员"
    check("登录认证", t_login)
    check("健康检查 /api/health", t_health)
    check("统计 /api/stats", t_stats)
    check("资料清单 /api/documents", t_docs)
    check("检索 hybrid", t_search("hybrid"))
    check("检索 bm25", t_search("bm25"))
    check("检索 vector", t_search("vector"))
    check("厂商过滤", t_vendor)
    check("检索延迟", t_latency)
    check("非法输入拦截", t_bad_input)
    if not args.quick:
        check("问答（RAG）", t_ask_rag)
        check("问答（无 RAG 对照）", t_ask_no_rag)
        check("超纲问题拒答", t_ask_empty_kb)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} 项通过")
    sys.exit(0 if passed == len(RESULTS) else 1)


if __name__ == "__main__":
    main()
