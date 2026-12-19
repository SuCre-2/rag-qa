"""并发压测：模拟 N 个用户同时提问，统计响应时间与成功率。

用法：
    python scripts/loadtest.py --concurrency 20 --rounds 1
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time

import httpx

BASE = "http://127.0.0.1:8000"
QUESTIONS = [
    "思科交换机怎么配置 Trunk？",
    "OSPF 邻居建立不起来的常见原因？",
    "H3C 交换机端口安全怎么配置？",
    "NAT 的静态映射和动态映射有什么区别？",
    "DHCP Snooping 的信任端口有什么作用？",
]


async def one_request(client: httpx.AsyncClient, idx: int) -> dict:
    q = QUESTIONS[idx % len(QUESTIONS)]
    t0 = time.perf_counter()
    first_token = None
    ok = False
    chars = 0
    err = ""
    try:
        async with client.stream("POST", BASE + "/api/ask",
                                 json={"question": q, "top_k": 5},
                                 timeout=180) as r:
            if r.status_code != 200:
                err = f"HTTP {r.status_code}"
                await r.aread()
            else:
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    ev = json.loads(line[5:])
                    if ev.get("type") == "delta":
                        if first_token is None:
                            first_token = time.perf_counter()
                        chars += len(ev.get("text", ""))
                    elif ev.get("type") == "done":
                        ok = True
    except Exception as e:
        err = f"{type(e).__name__}: {str(e)[:80]}"
    total = (time.perf_counter() - t0) * 1000
    return {"ok": ok, "total_ms": total, "chars": chars, "err": err,
            "first_ms": (first_token - t0) * 1000 if first_token else None}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--rounds", type=int, default=1)
    args = ap.parse_args()

    async with httpx.AsyncClient(timeout=180) as client:
        r = await client.post(BASE + "/api/auth/login", json={
            "username": os.environ.get("RAG_USER", "admin"),
            "password": os.environ.get("RAG_PASSWORD", "Admin@2026"),
        })
        r.raise_for_status()
        print("登录成功，开始压测：并发", args.concurrency, "轮数", args.rounds)

        all_res = []
        for rnd in range(args.rounds):
            t0 = time.perf_counter()
            tasks = [one_request(client, i) for i in range(args.concurrency)]
            res = await asyncio.gather(*tasks)
            dur = time.perf_counter() - t0
            all_res.extend(res)
            ok = sum(1 for x in res if x["ok"])
            print(f"第 {rnd + 1} 轮：{ok}/{len(res)} 成功，总耗时 {dur:.1f}s")

    ok_res = [x for x in all_res if x["ok"]]
    totals = [x["total_ms"] for x in ok_res]
    firsts = [x["first_ms"] for x in ok_res if x["first_ms"] is not None]
    srt = sorted(totals)
    def pct(p):
        return srt[min(len(srt) - 1, int(len(srt) * p))] if srt else 0
    print("\n== 结果 ==")
    print(f"请求数 {len(all_res)}，成功 {len(ok_res)}，失败 {len(all_res) - len(ok_res)}")
    if srt:
        print(f"端到端耗时：P50 {statistics.median(totals):.0f}ms  P95 {pct(0.95):.0f}ms  Max {max(totals):.0f}ms")
    if firsts:
        print(f"首字延迟：  P50 {statistics.median(firsts):.0f}ms  P95 {sorted(firsts)[int(len(firsts)*0.95)-1] if len(firsts)>1 else firsts[0]:.0f}ms")
    errs = [x["err"] for x in all_res if not x["ok"]]
    if errs:
        print("错误示例：", errs[:3])

    out = os.path.join(os.path.dirname(__file__), "..", "data", "loadtest_result.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"concurrency": args.concurrency, "rounds": args.rounds,
                   "total": len(all_res), "ok": len(ok_res),
                   "p50_ms": round(statistics.median(totals)) if totals else None,
                   "p95_ms": round(pct(0.95)) if totals else None,
                   "max_ms": round(max(totals)) if totals else None}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    asyncio.run(main())
