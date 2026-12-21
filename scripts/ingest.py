"""资料入库：扫描 config.yaml 里的 sources → 解析 → 分块 → 向量化 → 写 Chroma + BM25。

用法：
    python scripts/ingest.py                 # 增量入库（已入库来源跳过）
    python scripts/ingest.py --rebuild       # 清空后重建
    python scripts/ingest.py --limit 20      # 只处理前 20 个文件（调试）
    python scripts/ingest.py --dry-run       # 只解析分块，不写库，打印统计
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.chunker import chunk_document          # noqa: E402
from app.config import load_config              # noqa: E402
from app.parsers import parse_file              # noqa: E402
from app.textutil import guess_doc_type, guess_vendor, tokenize  # noqa: E402
from app.vision import process_file_figures      # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("ingest")

SUPPORTED = {".pdf", ".html", ".htm", ".md", ".markdown", ".txt"}


def iter_files(root: Path):
    if root.is_file():
        if root.suffix.lower() in SUPPORTED:
            yield root
        return
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix.lower() in SUPPORTED:
            yield p


def sha256_of(path: Path, limit_mb: int = 8) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--source", default="", help="只处理路径中包含该子串的文件")
    args = ap.parse_args()

    cfg = load_config()
    from app.service import RAGService
    svc = RAGService.get()

    if args.rebuild and not args.dry_run:
        logger.info("清空已有索引……")
        svc.vectors.reset()
        svc.bm25.reset()

    from sqlalchemy import select
    from app.db import Document
    with svc.vectors.S() as db:
        docs = db.execute(select(Document)).scalars().all()
        existing = {d.source_key: {"status": "ok" if d.status == "done" else d.status} for d in docs}

    excludes = cfg.get_path("curate.exclude_patterns", []) or []
    files: list[tuple[Path, dict]] = []
    for src in cfg.get("sources", []):
        root = Path(src["path"])
        if not root.exists():
            logger.warning("路径不存在，跳过：%s", root)
            continue
        for fp in iter_files(root):
            if args.source and args.source not in str(fp):
                continue
            if any(p.lower() in str(fp).lower() for p in excludes):
                logger.info("按 curate.exclude_patterns 跳过：%s", fp.name)
                continue
            files.append((fp, src))

    logger.info("待处理文件 %d 个", len(files))
    if args.limit:
        files = files[: args.limit]

    rows, total_chunks, total_chars, t0 = [], 0, 0, time.time()
    for i, (fp, src) in enumerate(files, 1):
        rel = str(fp)
        if not args.rebuild and rel in existing and existing[rel].get("status") == "ok":
            logger.info("[%d/%d] 跳过（已入库）：%s", i, len(files), fp.name)
            rows.append(existing[rel])
            continue
        try:
            if rel in existing:
                svc.vectors.delete_source(rel)
                svc.bm25.delete_source(rel)

            doc = parse_file(fp, cfg)
            vendor = src.get("vendor", "auto")
            if vendor in ("auto", None, ""):
                vendor = guess_vendor(
                    "\n".join(b.text for b in doc.blocks[:50]), fp.name)
            dtype = src.get("doc_type", "auto")
            if dtype in ("auto", None, ""):
                dtype = guess_doc_type(fp.name)

            chunks = chunk_document(doc, cfg)
            cap = int(cfg.get_path("curate.max_chunks_per_file", 0) or 0)
            if cap and len(chunks) > cap:
                total_before = len(chunks)
                # 均匀抽样，保留概述与正文分布，避免只留前面几章
                step = total_before / cap
                chunks = [chunks[int(i * step)] for i in range(cap)]
                logger.info("  %s 超上限，均匀抽样 %d/%d 块", fp.name, cap, total_before)

            # 元数据补全（来源级信息）
            for c in chunks:
                c.meta.update({
                    "source": rel,
                    "file": fp.name,
                    "vendor": vendor,
                    "doc_type": dtype,
                    "version": str(src.get("version", "unknown")),
                })

            if args.dry_run:
                total_chunks += len(chunks)
                total_chars += sum(len(c.text) for c in chunks)
                logger.info("[%d/%d] %s → %d 块 (%d 字)", i, len(files), fp.name,
                            len(chunks), sum(len(c.text) for c in chunks))
                continue

            sha = sha256_of(fp)
            for c in chunks:
                c.meta["sha256"] = sha
            # 图片 OCR + 拓扑/图示视觉理解（全部格式；失败不影响文本入库）
            if cfg.get_path("vision.enabled", True):
                try:
                    base_meta = {
                        "source": rel, "file": fp.name, "vendor": vendor,
                        "doc_type": dtype, "version": str(src.get("version", "unknown")),
                        "sha256": sha,
                    }
                    fig_chunks = process_file_figures(fp, base_meta, cfg)
                    if fig_chunks:
                        chunks.extend(fig_chunks)
                        logger.info("  %s 图片片段 %d 个", fp.name, len(fig_chunks))
                except Exception as e:
                    logger.warning("  %s 图片理解失败（跳过）：%s", fp.name, e)
            # documents 记录（存在则更新）
            from app.db import Document as _Doc
            with svc.vectors.S() as db:
                row = db.execute(select(_Doc).where(_Doc.source_key == rel)).scalar_one_or_none()
                if row is None:
                    row = _Doc(filename=fp.name, stored_path=rel, source_key=rel,
                               vendor=vendor, doc_type=dtype,
                               version=str(src.get("version", "")), sha256=sha,
                               size_bytes=fp.stat().st_size, status="done")
                    db.add(row)
                else:
                    row.filename = fp.name; row.vendor = vendor; row.doc_type = dtype
                    row.version = str(src.get("version", "")); row.sha256 = sha
                    row.size_bytes = fp.stat().st_size; row.status = "done"
                    row.error = None
                db.commit()

            embs = svc.embedder.encode_docs([c.embed_text for c in chunks])
            svc.vectors.add([c.meta["id"] for c in chunks], embs,
                            [c.text for c in chunks], [c.meta for c in chunks])
            svc.bm25.add(chunks, lambda t: tokenize(
                t, cfg.get_path("tokenizer.keep_phrases", True),
                cfg.get_path("tokenizer.phrase_max_words", 4)))
            svc.bm25.version = svc.vectors.version

            total_chunks += len(chunks)
            total_chars += sum(len(c.text) for c in chunks)
            rows.append({
                "source": rel, "file": fp.name, "vendor": vendor, "doc_type": dtype,
                "version": str(src.get("version", "")), "chunks": len(chunks),
                "chars": sum(len(c.text) for c in chunks),
                "sha256": sha256_of(fp), "status": "ok",
            })
            logger.info("[%d/%d] %s → %d 块", i, len(files), fp.name, len(chunks))
        except Exception as e:
            logger.exception("处理失败：%s", fp)
            rows.append({"source": rel, "file": fp.name, "status": f"error: {e}"})

    logger.info("完成：%d 个文件，%d 块，%.1f 万字，耗时 %.1fs",
                len(files), total_chunks, total_chars / 10000, time.time() - t0)
    logger.info("库内现状：向量 %d 块 / BM25 %d 块 / 模型 %s(%d维)",
                svc.vectors.count(), svc.bm25.count(),
                svc.embedder.model_name, svc.embedder.dim)


if __name__ == "__main__":
    main()
