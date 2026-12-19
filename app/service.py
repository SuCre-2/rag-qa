"""把解析之外的所有组件装配成一个可复用的服务对象。"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterator

from .config import Config, load_config
from .embedder import Embedder
from .generator import Generator, format_sources
from .retriever import HybridRetriever
from .stores import BM25Store, VectorStore
from .textutil import tokenize

logger = logging.getLogger(__name__)


class RAGService:
    _instance: "RAGService | None" = None
    _lock = threading.Lock()

    def __init__(self, cfg: Config | None = None):
        self.cfg = cfg or load_config()
        self.write_lock = threading.Lock()
        from .db import init_db
        init_db(self.cfg)
        t0 = time.perf_counter()

        def _load_emb():
            ts = time.perf_counter()
            e = Embedder(self.cfg)
            logger.info("嵌入模型加载完成（%.1fs）", time.perf_counter() - ts)
            return e

        def _load_stores():
            ts = time.perf_counter()
            v = VectorStore(self.cfg)
            b = BM25Store(self.cfg)
            logger.info("向量/BM25 索引加载完成（%.1fs）", time.perf_counter() - ts)
            return v, b

        # 模型加载与 MySQL/索引加载并行，缩短启动等待
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="startup") as ex:
            f_emb = ex.submit(_load_emb)
            f_stores = ex.submit(_load_stores)
            self.embedder = f_emb.result()
            self.vectors, self.bm25 = f_stores.result()
        logger.info("服务组件加载耗时 %.1fs（模型与索引并行）", time.perf_counter() - t0)
        self.retriever = HybridRetriever(self.cfg, self.embedder, self.vectors, self.bm25)
        self.generator = Generator(self.cfg)
        # 检索结果缓存：同问题 + 同参数 + 同索引版本直接复用
        self._retr_cache: dict = {}
        self._cache_version = -1
        self._cache_ttl = float(self.cfg.get_path("retrieval.cache_ttl_s", 300))

    @classmethod
    def get(cls) -> "RAGService":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    # ------------------------------------------------------------------
    def stats(self) -> dict:
        sources = self.vectors.source_counts()
        vendors: dict[str, int] = {}
        for m in self.vectors.all_metadatas():
            v = m.get("vendor", "?")
            vendors[v] = vendors.get(v, 0) + 1
        return {
            "chunks_vector": self.vectors.count(),
            "chunks_bm25": self.bm25.count(),
            "vector_backend": self.vectors.backend,
            "sources": sources,
            "vendors": vendors,
            "embedder": {
                "name": self.embedder.model_name,
                "dim": self.embedder.dim,
                "device": self.embedder.device,
            },
            "generator": {
                "model": self.generator.model,
                "configured": self.generator.client is not None,
            },
            "params": {
                "chunk_max": self.cfg.get_path("chunk.max_chars"),
                "chunk_overlap": self.cfg.get_path("chunk.overlap_chars"),
                "hard_max": self.cfg.get_path("chunk.hard_max_chars"),
                "bm25_top_k": self.retriever.bm25_top_k,
                "vector_top_k": self.retriever.vector_top_k,
                "rrf_k": self.retriever.rrf_k,
                "final_top_k": self.retriever.final_top_k,
                "temperature": self.generator.temperature,
            },
        }

    # ------------------------------------------------------------------
    # 资料管理
    # ------------------------------------------------------------------
    def list_documents(self) -> list[dict]:
        from sqlalchemy import select
        from .db import Document
        with self.vectors.S() as db:
            rows = db.execute(select(Document).order_by(Document.id)).scalars().all()
        return [{
            "id": r.id, "source": r.stored_path, "file": r.filename,
            "vendor": r.vendor, "doc_type": r.doc_type, "version": r.version,
            "chunks": r.chunks_count, "status": r.status, "error": r.error,
            "size_bytes": r.size_bytes, "uploaded_by": r.uploaded_by,
            "created_at": r.created_at.isoformat() if r.created_at else "",
        } for r in rows]

    def delete_document(self, source: str) -> dict:
        """删除一份资料：MySQL 与内存索引同步清理。"""
        with self.write_lock:
            before = self.vectors.count()
            self.vectors.delete_source(source)
            self.bm25.delete_source(source)
            self.bm25.version = self.vectors.version
            removed = before - self.vectors.count()
        return {"source": source, "removed_chunks": removed,
                "chunks_vector": self.vectors.count(), "chunks_bm25": self.bm25.count()}

    def reingest_document(self, source: str) -> dict:
        """重新解析并入库单个文件（先删旧片段，再按当前参数重建）。"""
        from pathlib import Path

        from .chunker import chunk_document
        from .parsers import parse_file
        from .textutil import guess_doc_type, guess_vendor, tokenize

        path = Path(source)
        if not path.exists():
            raise FileNotFoundError(source)
        with self.write_lock:
            self.vectors.delete_source(source)
            self.bm25.delete_source(source)

            doc = parse_file(path, self.cfg)
            chunks = chunk_document(doc, self.cfg)
            vendor = guess_vendor("\n".join(b.text for b in doc.blocks[:50]), path.name)
            dtype = guess_doc_type(path.name)
            for c in chunks:
                c.meta.update({"source": source, "file": path.name, "vendor": vendor,
                               "doc_type": dtype, "version": "unknown"})
            embs = self.embedder.encode_docs([c.embed_text for c in chunks])
            self.vectors.add([c.meta["id"] for c in chunks], embs,
                             [c.text for c in chunks], [c.meta for c in chunks])
            self.bm25.add(chunks, lambda t: tokenize(
                t, self.cfg.get_path("tokenizer.keep_phrases", True),
                self.cfg.get_path("tokenizer.phrase_max_words", 4)))
            self.bm25.version = self.vectors.version
        return {"source": source, "chunks": len(chunks), "vendor": vendor}

    def retrieve_cached(self, query: str, top_k: int | None = None,
                        vendor: str | None = None) -> list[dict]:
        import time as _t
        self.vectors.maybe_reload()
        self.bm25.maybe_reload()
        ver = self.vectors.version
        if ver != self._cache_version:
            self._retr_cache.clear()
            self._cache_version = ver
        key = (query, vendor or "all", top_k or self.retriever.final_top_k)
        now = _t.time()
        item = self._retr_cache.get(key)
        if item and now - item[0] < self._cache_ttl:
            return item[1]
        hits = self.retriever.retrieve(query, top_k or None, vendor)
        if len(self._retr_cache) > 1024:
            self._retr_cache.clear()
        self._retr_cache[key] = (now, hits)
        return hits

    async def astream(self, question: str, use_rag: bool = True, vendor: str | None = None,
                      top_k: int | None = None, temperature: float | None = None,
                      history: list[dict] | None = None):
        """异步事件流：meta → delta... → sources → done。"""
        import asyncio
        t0 = time.perf_counter()
        query = question
        if use_rag:
            for h in reversed(history or []):
                if h.get("role") in ("user", "human"):
                    prev = (h.get("text") or "").strip()
                    if prev and prev != question:
                        query = f"{prev} {question}"
                    break
            hits = await asyncio.to_thread(self.retrieve_cached, query, top_k, vendor)
        else:
            hits = []
        t_retr = (time.perf_counter() - t0) * 1000
        yield {"type": "meta", "hits": len(hits), "retrieval_ms": round(t_retr, 1)}

        if temperature is not None:
            self.generator.temperature = float(temperature)
        t_gen = time.perf_counter()
        async for delta in self.generator.astream(question, hits, use_rag, vendor, history):
            yield {"type": "delta", "text": delta}
        yield {"type": "sources", "sources": format_sources(hits)}
        yield {"type": "done", "retrieval_ms": round(t_retr, 1),
               "generation_ms": round((time.perf_counter() - t_gen) * 1000, 1)}

    def search(self, query: str, vendor: str | None = None, top_k: int | None = None,
               mode: str = "hybrid") -> list[dict]:
        self.vectors.maybe_reload()
        self.bm25.maybe_reload()
        if mode == "bm25":
            hits = self.retriever.search_bm25(query, top_k or self.retriever.final_top_k,
                                              {"vendor": vendor} if vendor and vendor != "all" else None)
        elif mode == "vector":
            hits = self.retriever.search_vector(query, top_k or self.retriever.final_top_k,
                                                {"vendor": vendor} if vendor and vendor != "all" else None)
        else:
            hits = self.retriever.retrieve(query, top_k, vendor)
        return hits

    def ask_stream(self, question: str, use_rag: bool = True, vendor: str | None = None,
                   top_k: int | None = None, temperature: float | None = None,
                   history: list[dict] | None = None):
        """返回 (meta, generator-of-events)。首包给出检索耗时，尾包给出来源。"""
        t0 = time.perf_counter()
        self.vectors.maybe_reload()
        self.bm25.maybe_reload()
        if use_rag:
            # 追问场景：把上一轮的问题拼进来再做检索，解决"它/这个/2 个"这类指代丢失主题的问题
            query = question
            for h in reversed(history or []):
                if h.get("role") in ("user", "human"):
                    prev = (h.get("text") or "").strip()
                    if prev and prev != question:
                        query = f"{prev} {question}"
                    break
            hits = self.retriever.retrieve(query, top_k or None, vendor)
        else:
            hits = []
        t_retr = (time.perf_counter() - t0) * 1000

        if temperature is not None:
            self.generator.temperature = float(temperature)

        def events():
            t_gen = time.perf_counter()
            for delta in self.generator.stream(question, hits, use_rag, vendor, history):
                yield {"type": "delta", "text": delta}
            yield {
                "type": "sources",
                "sources": format_sources(hits),
            }
            yield {
                "type": "done",
                "retrieval_ms": round(t_retr, 1),
                "generation_ms": round((time.perf_counter() - t_gen) * 1000, 1),
            }

        meta = {"hits": len(hits), "retrieval_ms": round(t_retr, 1)}
        return meta, events()
