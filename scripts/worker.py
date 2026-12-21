"""后台任务 worker：从 MySQL 的 jobs 表领取入库任务并执行。

用法：
    python scripts/worker.py           # 常驻轮询
    python scripts/worker.py --once    # 处理完当前待办就退出
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.chunker import chunk_document           # noqa: E402
from app.config import load_config               # noqa: E402
from app.db import Document, Job, session_factory  # noqa: E402
from app.parsers import parse_file               # noqa: E402
from app.service import RAGService               # noqa: E402
from app.textutil import tokenize                # noqa: E402
from app.vision import process_file_figures      # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("worker")


def claim_job(cfg) -> Job | None:
    S = session_factory(cfg)
    with S() as s:
        job = s.execute(
            select(Job).where(Job.status == "pending")
            .order_by(Job.id).limit(1).with_for_update(skip_locked=True)
        ).scalar_one_or_none()
        if not job:
            return None
        job.status = "running"
        job.started_at = datetime.now()
        s.commit()
        s.refresh(job)
        # 脱离 session 后对象仍可读
        return Job(id=job.id, kind=job.kind, payload=dict(job.payload or {}))


def finish_job(cfg, job_id: int, ok: bool, error: str = ""):
    S = session_factory(cfg)
    with S() as s:
        job = s.get(Job, job_id)
        if job:
            job.status = "done" if ok else "failed"
            job.error = error or None
            job.finished_at = datetime.now()
            s.commit()


def process_ingest(cfg, svc: RAGService, payload: dict):
    doc_id = payload.get("document_id")
    S = session_factory(cfg)

    with S() as s:
        doc = s.get(Document, doc_id)
        if not doc:
            raise RuntimeError(f"document {doc_id} 不存在")
        path = Path(doc.stored_path)
        filename, stored_path = doc.filename, doc.stored_path
        vendor, doc_type, version, sha = doc.vendor, doc.doc_type, doc.version, doc.sha256
        doc.status = "parsing"
        doc.error = None
        s.commit()
    if not path.exists():
        raise RuntimeError(f"文件不存在：{stored_path}")

    t0 = time.time()
    parsed = parse_file(path, cfg)
    chunks = chunk_document(parsed, cfg)
    base_meta = {"source": stored_path, "file": filename, "vendor": vendor,
                 "doc_type": doc_type, "version": version, "sha256": sha}
    for c in chunks:
        c.meta.update(base_meta)
    log.info("解析完成 %s：%d 块", filename, len(chunks))
    if cfg.get_path("vision.enabled", True):
        try:
            fig_chunks = process_file_figures(path, base_meta, cfg)
            if fig_chunks:
                chunks.extend(fig_chunks)
                log.info("图片 OCR/理解 %s：%d 块", filename, len(fig_chunks))
        except Exception as e:
            log.warning("图片 OCR/理解失败（跳过）：%s", e)

    with S() as s:
        doc = s.get(Document, doc_id)
        doc.status = "embedding"
        s.commit()

    embs = svc.embedder.encode_docs([c.embed_text for c in chunks])
    svc.vectors.add([c.meta["id"] for c in chunks], embs,
                    [c.text for c in chunks], [c.meta for c in chunks])
    svc.bm25.add(chunks, lambda t: tokenize(
        t, cfg.get_path("tokenizer.keep_phrases", True),
        cfg.get_path("tokenizer.phrase_max_words", 4)))
    svc.bm25.version = svc.vectors.version

    with S() as s:
        doc = s.get(Document, doc_id)
        doc.status = "done"
        doc.chunks_count = len(chunks)
        doc.error = None
        s.commit()
    log.info("入库完成 %s：%d 块，%.1fs", filename, len(chunks), time.time() - t0)


def run_once(cfg, svc, job: Job) -> bool:
    try:
        if job.kind == "ingest":
            process_ingest(cfg, svc, job.payload)
        else:
            raise RuntimeError(f"未知任务类型：{job.kind}")
        finish_job(cfg, job.id, True)
        return True
    except Exception as e:
        log.exception("任务 %s 失败", job.id)
        finish_job(cfg, job.id, False, str(e)[:500])
        if job.kind == "ingest" and job.payload.get("document_id"):
            S = session_factory(cfg)
            with S() as s:
                doc = s.get(Document, job.payload["document_id"])
                if doc and doc.status != "done":
                    doc.status = "failed"
                    doc.error = str(e)[:500]
                    s.commit()
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()

    cfg = load_config()
    log.info("worker 启动，加载模型与索引……")
    svc = RAGService.get()
    log.info("worker 就绪（知识库 %d 块）", svc.vectors.count())

    while True:
        job = claim_job(cfg)
        if not job:
            if args.once:
                log.info("没有待办任务，退出")
                break
            time.sleep(2)
            continue
        log.info("领取任务 #%s %s %s", job.id, job.kind, job.payload)
        run_once(cfg, svc, job)


if __name__ == "__main__":
    main()
