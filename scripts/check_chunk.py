"""分块质量自查：不写库，打印块统计与样例，便于对照调整参数。

用法：
    python scripts/check_chunk.py "D:/Desktop/思科官方文档/01_Layer2配置指南_VLAN-Trunk-STP.pdf"
    python scripts/check_chunk.py --dir "D:/Desktop/资料/RAG语料/txt" --limit 3
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.chunker import chunk_document
from app.config import load_config
from app.parsers import parse_file

SUPPORTED = {".pdf", ".html", ".htm", ".md", ".markdown", ".txt"}


def report(fp: Path, cfg):
    doc = parse_file(fp, cfg)
    chunks = chunk_document(doc, cfg)
    if not chunks:
        print(f"\n== {fp.name}: 无块")
        return
    lens = [len(c.text) for c in chunks]
    cmds = [c for c in chunks if c.meta["is_command"]]
    heads = {c.meta["heading_path"] for c in chunks if c.meta["heading_path"]}
    print(f"\n== {fp.name}")
    print(f"   块数 {len(chunks)}｜命令块 {len(cmds)} ({len(cmds)/len(chunks):.0%})"
          f"｜平均 {statistics.mean(lens):.0f} 字｜中位 {statistics.median(lens):.0f}"
          f"｜最长 {max(lens)}｜标题路径 {len(heads)} 条")
    over = [c for c in chunks if len(c.text) > cfg.get_path("chunk.hard_max_chars")]
    tiny = [c for c in chunks if len(c.text) < 30]
    print(f"   超过硬上限 {len(over)}｜短于30字 {len(tiny)}")
    print("   —— 正文样例 ——")
    for c in [x for x in chunks if not x.meta["is_command"]][:2]:
        print(f"   [{c.meta['page']}p | {c.meta['heading_path'][:40]}] {c.text[:120]}…")
    print("   —— 命令块样例 ——")
    for c in cmds[:2]:
        print(f"   [{c.meta['page']}p] " + c.text[:160].replace("\n", "\n      "))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default="")
    ap.add_argument("--dir", default="")
    ap.add_argument("--limit", type=int, default=2)
    args = ap.parse_args()
    cfg = load_config()

    if args.path:
        report(Path(args.path), cfg)
    if args.dir:
        files = [p for p in sorted(Path(args.dir).rglob("*"))
                 if p.is_file() and p.suffix.lower() in SUPPORTED][: args.limit]
        for f in files:
            report(f, cfg)


if __name__ == "__main__":
    main()
