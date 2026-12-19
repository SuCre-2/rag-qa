"""从 ModelScope 下载 BGE-M3（国内网络可达），补齐开题报告指定的嵌入模型。

用法：python scripts/download_model.py [--dest models/bge-m3]
下载完成后 config.yaml 的 embedding.model 指向该目录即可（或保持 auto，系统会自动优先使用）。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

FILES = [
    "config.json", "config_sentence_transformers.json", "modules.json",
    "sentence_bert_config.json", "tokenizer.json", "tokenizer_config.json",
    "special_tokens_map.json", "sentencepiece.bpe.model",
    "pytorch_model.bin", "1_Pooling/config.json",
]
DEFAULT_REPO = "BAAI/bge-m3"
API = "https://modelscope.cn/api/v1/models/{repo}/repo?Revision=master&FilePath="


def download(path: str, dest: Path, repo: str):
    url = API.format(repo=repo) + urllib.parse.quote(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while chunk := r.read(1024 * 1024):
            f.write(chunk)
            got += len(chunk)
            if total:
                pct = got / total * 100
                print(f"\r  {path}: {pct:5.1f}% ({got/1048576:.0f}/{total/1048576:.0f} MB)",
                      end="", flush=True)
    print()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--dest", default="")
    ap.add_argument("--files", default="")
    args = ap.parse_args()
    dest = Path(args.dest or f"models/{args.repo.split('/')[-1]}")
    dest.mkdir(parents=True, exist_ok=True)
    files = [f for f in (args.files.split(",") if args.files else FILES) if f]
    print(f"下载 {args.repo} → {dest.resolve()}")
    for f in files:
        target = dest / f
        if target.exists() and target.stat().st_size > 0:
            print(f"  跳过已存在：{f}")
            continue
        try:
            download(f, target, args.repo)
        except Exception as e:
            print(f"  失败 {f}: {e}")
    print("完成。把 config.yaml 的 embedding.model 改为", str(dest.as_posix()))


if __name__ == "__main__":
    sys.exit(main())
