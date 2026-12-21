"""全语料图片 OCR + 视觉理解入库（图片 → 可检索文本片段）。

用法：
    python scripts/ingest_figures.py                    # 处理全部语料图片
    python scripts/ingest_figures.py --source 08-课程实验 # 只处理指定目录/文件
    python scripts/ingest_figures.py --limit-images 5 --dry-run
    python scripts/ingest_figures.py --force            # 忽略视觉缓存重新调模型

说明：
- 结果按图片内容 sha1 缓存到 data/vision_cache/，图片副本保存到 data/figures/；
- 生成的片段 kind="image"，写入 MySQL chunks 表并 bump index_version；
- 不删除、不修改原有文本片段；重复执行会替换同一来源下的旧 image 片段。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config
from app.vision import (FigureItem, analyze_figure, extract_figures,
                        make_figure_chunk, _is_topology_context)
from app.embedder import Embedder
from app.textutil import tokenize

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("ingest_figures")

SUPPORTED = {".pdf", ".html", ".htm", ".md", ".markdown"}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def iter_files(cfg: dict, source_filter: str = "") -> list[tuple[Path, dict]]:
    out: list[tuple[Path, dict]] = []
    for src in cfg.get("sources", []):
        root = Path(src["path"])
        if not root.exists():
            continue
        paths = [root] if root.is_file() else sorted(root.rglob("*"))
        for fp in paths:
            if not fp.is_file() or fp.suffix.lower() not in SUPPORTED:
                continue
            if source_filter and source_filter.lower() not in str(fp).lower():
                continue
            out.append((fp, src))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="", help="只处理路径包含该子串的文件")
    ap.add_argument("--ext", default="", help="只处理指定扩展名，如 pdf / html / md")
    ap.add_argument("--limit-files", type=int, default=0)
    ap.add_argument("--limit-images", type=int, default=0)
    ap.add_argument("--workers", type=int, default=0, help="并发请求数（默认取 config vision.concurrency）")
    ap.add_argument("--force", action="store_true", help="忽略缓存重新分析")
    ap.add_argument("--dry-run", action="store_true", help="只抽取并统计，不调用模型、不写库")
    args = ap.parse_args()

    cfg = load_config()
    files = iter_files(cfg, args.source)
    if args.ext:
        exts = {("." + e.strip().lower().lstrip(".")) for e in args.ext.split(",") if e.strip()}
        if ".htm" in exts:
            exts.add(".html")
        files = [(fp, src) for fp, src in files if fp.suffix.lower() in exts]
    if args.limit_files:
        files = files[: args.limit_files]
    logger.info("待扫描文件 %d 个（source=%s）", len(files), args.source or "全部")

    from sqlalchemy import delete, func, select
    from app.db import (ChunkRow, Document, bump_index_version, encode_vec,
                        session_factory)

    S = session_factory(cfg)
    doc_meta: dict[str, dict] = {}
    with S() as s:
        for d in s.execute(select(Document)).scalars().all():
            doc_meta[d.source_key] = {
                "id": d.id, "file": d.filename, "vendor": d.vendor,
                "doc_type": d.doc_type, "version": d.version, "sha256": d.sha256,
            }

    # 1) 收集图片任务
    tasks: list[tuple[str, Path, dict, FigureItem]] = []
    per_file_count = {}
    for fp, src in files:
        source = str(fp)
        if fp.suffix.lower() not in SUPPORTED:
            continue
        try:
            items = extract_figures(fp, cfg)
        except Exception as e:
            logger.warning("抽取图片失败 %s: %s", fp.name, e)
            continue
        if args.limit_images and len(tasks) + len(items) > args.limit_images:
            items = items[: max(0, args.limit_images - len(tasks))]
        if items:
            per_file_count[fp.name] = len(items)
            meta = doc_meta.get(source)
            if not meta:
                meta = {
                    "id": None, "file": fp.name,
                    "vendor": src.get("vendor", "general") if src.get("vendor") != "auto" else "general",
                    "doc_type": src.get("doc_type", "手册") if src.get("doc_type") != "auto" else "手册",
                    "version": str(src.get("version", "-")),
                    "sha256": "",
                }
            tasks.extend((source, fp, meta, it) for it in items)
        if args.limit_images and len(tasks) >= args.limit_images:
            break

    total = len(tasks)
    logger.info("共发现图片任务 %d 张（涉及 %d 个文件）", total, len(per_file_count))
    if args.dry_run:
        topo_n = sum(1 for _, _, _, it in tasks if _is_topology_context(it))
        logger.info("其中 拓扑/图形候选（走视觉模型）= %d，其余 %d 张仅本地 OCR", topo_n, total - topo_n)
        for name, n in sorted(per_file_count.items(), key=lambda x: -x[1])[:30]:
            logger.info("  %s: %d 张", name, n)
        return

    # 2) 并发调用视觉理解（磁盘缓存自动命中）
    workers = args.workers or int(cfg.get_path("vision.concurrency", 6))
    workers = max(1, workers)
    from concurrent.futures import ThreadPoolExecutor, as_completed

    grouped: dict[str, list] = {}
    source_path: dict[str, Path] = {}
    source_src: dict[str, dict] = {}
    ok = skipped = failed = cached_hits = 0
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vision") as ex:
        futs = {
            ex.submit(analyze_figure, item, cfg, args.force): (source, fp, meta, item)
            for source, fp, meta, item in tasks
        }
        done = 0
        for fut in as_completed(futs):
            source, fp, meta, item = futs[fut]
            done += 1
            try:
                res = fut.result()
            except Exception as e:
                failed += 1
                logger.warning("视觉分析异常 %s p%s: %s", fp.name, item.page, e)
                continue
            if res.get("error"):
                failed += 1
                logger.warning("视觉分析失败 %s p%s: %s", fp.name, item.page, res["error"])
                continue
            if res.get("skipped"):
                skipped += 1
                continue
            if res.get("cached"):
                cached_hits += 1
            for k in usage_total:
                usage_total[k] += int((res.get("usage") or {}).get(k, 0) or 0)
            base_meta = {
                "source": source, "file": meta.get("file", fp.name),
                "vendor": meta.get("vendor", "general"),
                "doc_type": meta.get("doc_type", "手册"),
                "version": str(meta.get("version", "-")),
                "sha256": meta.get("sha256", ""),
            }
            chunk = make_figure_chunk(item, res, base_meta, cfg)
            if chunk is None:
                skipped += 1
            else:
                grouped.setdefault(source, []).append(chunk)
                source_path[source] = fp
                source_src[source] = meta
                ok += 1
            if done % 20 == 0 or done == total:
                elapsed = time.time() - t0
                logger.info("进度 %d/%d（入库 %d，跳过 %d，失败 %d，命中缓存 %d，%.0fs）",
                            done, total, ok, skipped, failed, cached_hits, elapsed)

    logger.info("视觉分析完成：片段 %d，跳过 %d，失败 %d，命中缓存 %d，耗时 %.0fs",
                ok, skipped, failed, cached_hits, time.time() - t0)
    logger.info("模型 token：%s", usage_total)
    if not grouped:
        logger.warning("没有生成任何图片片段")
        return

    # 3) 向量化
    logger.info("加载嵌入模型并编码 %d 个图片片段……", ok)
    embedder = Embedder(cfg)
    all_chunks = [c for cs in grouped.values() for c in cs]
    embs = embedder.encode_docs([c.embed_text for c in all_chunks])
    logger.info("编码完成：%d 维", len(embs[0]) if embs else 0)

    # 4) 写 MySQL：只替换同一来源下的 image 片段，不动文本片段
    now = __import__("datetime").datetime.now()
    keep_phrases = cfg.get_path("tokenizer.keep_phrases", True)
    max_words = cfg.get_path("tokenizer.phrase_max_words", 4)
    touched = set(grouped.keys())
    idx = 0
    with S() as s:
        max_seq_map = {
            src: int(mx or 0) for src, mx in s.execute(
                select(ChunkRow.source, func.max(ChunkRow.seq))
                .where(ChunkRow.source.in_(touched))
                .group_by(ChunkRow.source)
            ).all()
        }
        s.execute(delete(ChunkRow).where(ChunkRow.source.in_(touched), ChunkRow.kind == "image"))
        for source, chunks in grouped.items():
            doc = s.execute(select(Document).where(Document.source_key == source)).scalar_one_or_none()
            if doc is None:
                fp = source_path[source]
                meta = source_src.get(source, {})
                doc = Document(
                    filename=meta.get("file", fp.name), stored_path=source, source_key=source,
                    vendor=meta.get("vendor", "general"), doc_type=meta.get("doc_type", "手册"),
                    version=str(meta.get("version", "-")), size_bytes=fp.stat().st_size if fp.exists() else 0,
                    sha256=sha256_of(fp) if fp.exists() else "", chunks_count=0,
                    status="done", created_at=now, updated_at=now,
                )
                s.add(doc)
                s.flush()
            max_seq = max_seq_map.get(source, 0)
            for j, c in enumerate(chunks, start=1):
                emb = embs[idx]; idx += 1
                toks = tokenize(c.text, keep_phrases, max_words)
                s.add(ChunkRow(
                    id=c.id[:32], doc_id=doc.id, seq=max_seq + j,
                    text=c.text, heading_path=c.meta.get("heading_path", "")[:512],
                    page=int(c.meta.get("page") or 0), page_end=int(c.meta.get("page_end") or 0),
                    kind="image", is_command=False, chars=len(c.text),
                    source=source, file=c.meta.get("file", doc.filename),
                    vendor=doc.vendor, doc_type=doc.doc_type, version=doc.version,
                    embedding=encode_vec(emb), tokens=json.dumps(toks, ensure_ascii=False),
                    created_at=now,
                ))
            s.flush()
            n = int(s.scalar(select(func.count()).select_from(ChunkRow).where(ChunkRow.doc_id == doc.id)) or 0)
            doc.chunks_count = n
            doc.updated_at = now
        s.commit()
    new_ver = bump_index_version(cfg)
    logger.info("已写入 %d 个图片片段（%d 个文档），index_version=%s", ok, len(grouped), new_ver)


if __name__ == "__main__":
    main()
