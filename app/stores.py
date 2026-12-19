"""知识库存储：MySQL 是唯一真源，内存里维护向量矩阵与 BM25 索引。

- 启动时从 chunks 表加载（向量 BLOB + 预计算 tokens）
- 写入/删除先落 MySQL，再更新内存
- `index_version` 变化（其它进程/worker 改了数据）时自动重载
"""
from __future__ import annotations

import json
import logging
import os
import pickle
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from sqlalchemy import delete, func, select

from .chunker import Chunk
from .config import Config
from .db import (ChunkRow, Document, Meta, bump_index_version, decode_vec,
                 encode_vec, session_factory)
from .textutil import tokenize

logger = logging.getLogger(__name__)

CHECK_INTERVAL = 2.0


def _meta_of(r) -> dict:
    return {
        "id": r.id, "source": r.source, "file": r.file, "vendor": r.vendor,
        "doc_type": r.doc_type, "version": r.version, "page": r.page,
        "page_end": r.page_end, "heading_path": r.heading_path,
        "kind": r.kind, "is_command": bool(r.is_command), "chars": r.chars,
    }



def _where_match(meta: dict, where: dict | None) -> bool:
    if not where:
        return True
    for k, v in where.items():
        if isinstance(v, (list, tuple, set)):
            if meta.get(k) not in v:
                return False
        elif meta.get(k) != v:
            return False
    return True


_SNAPSHOT_LOCK = threading.RLock()
_SHARED = {"key": None, "data": None}


def _snapshot_dir(cfg: Config) -> Path:
    root = cfg.get("_root", ".") if isinstance(cfg, dict) else "."
    p = Path(root) / "data" / "index"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _read_chunks_from_db(S) -> dict:
    """一次性读取全部 chunks（embedding + tokens），作为向量与 BM25 的共享数据源。"""
    with S() as s:
        rows = s.execute(
            select(ChunkRow.id, ChunkRow.text, ChunkRow.heading_path,
                   ChunkRow.page, ChunkRow.page_end, ChunkRow.kind,
                   ChunkRow.is_command, ChunkRow.chars, ChunkRow.source,
                   ChunkRow.file, ChunkRow.vendor, ChunkRow.doc_type,
                   ChunkRow.version, ChunkRow.embedding, ChunkRow.tokens)
            .order_by(ChunkRow.doc_id, ChunkRow.seq)
        ).all()
        row_v = s.get(Meta, "index_version")
        version = int(row_v.value) if row_v else 0
    ids, texts, metas, tokens, vecs = [], [], [], [], []
    for r in rows:
        ids.append(r.id)
        texts.append(r.text)
        metas.append(_meta_of(r))
        try:
            tokens.append(json.loads(r.tokens or "[]"))
        except Exception:
            tokens.append([])
        vecs.append(decode_vec(r.embedding) if r.embedding else None)
    mat = None
    dims = [len(v) for v in vecs if v is not None]
    if dims:
        mat = np.zeros((len(rows), dims[0]), dtype=np.float32)
        for i, v in enumerate(vecs):
            if v is not None:
                mat[i] = v
    return {"version": version, "ids": ids, "texts": texts,
            "metas": metas, "tokens": tokens, "vecs": mat}


def _read_snapshot(cfg: Config, version: int) -> dict | None:
    d = _snapshot_dir(cfg)
    manifest = d / "snapshot.json"
    if not manifest.exists():
        return None
    try:
        m = json.loads(manifest.read_text(encoding="utf-8"))
        if int(m.get("version", -1)) != int(version):
            return None
        vpath = d / f"snapshot_v{version}.npy"
        mpath = d / f"snapshot_v{version}.pkl"
        if not vpath.exists() or not mpath.exists():
            return None
        mat = np.load(vpath, mmap_mode="r")
        with open(mpath, "rb") as f:
            meta = pickle.load(f)
        if len(meta.get("ids", [])) != int(m.get("count", -1)):
            return None
        return {"version": int(version), "ids": meta["ids"], "texts": meta["texts"],
                "metas": meta["metas"], "tokens": meta["tokens"], "vecs": mat}
    except Exception as e:
        logger.warning("读取索引快照失败，改为从 MySQL 加载：%s", str(e)[:120])
        return None


def _write_snapshot(cfg: Config, data: dict) -> None:
    if not data.get("ids") or data.get("vecs") is None:
        return
    try:
        d = _snapshot_dir(cfg)
        version = int(data["version"])
        tag = f"{os.getpid()}_{threading.get_ident()}"
        tmpv = d / f".snapshot_v{version}_{tag}.npy.tmp"
        tmpm = d / f".snapshot_v{version}_{tag}.pkl.tmp"
        tmpman = d / f".snapshot_{tag}.json.tmp"
        with open(tmpv, "wb") as f:
            np.save(f, data["vecs"])
        with open(tmpm, "wb") as f:
            pickle.dump({k: data[k] for k in ("ids", "texts", "metas", "tokens")},
                        f, protocol=pickle.HIGHEST_PROTOCOL)
        vpath = d / f"snapshot_v{version}.npy"
        mpath = d / f"snapshot_v{version}.pkl"
        os.replace(tmpv, vpath)
        os.replace(tmpm, mpath)
        with open(tmpman, "w", encoding="utf-8") as f:
            json.dump({"version": version, "count": len(data["ids"])}, f, ensure_ascii=False)
        os.replace(tmpman, d / "snapshot.json")
        # 清理旧版本快照，避免频繁上传/重建导致快照累积占用磁盘
        keep = {f"snapshot_v{version}.npy", f"snapshot_v{version}.pkl"}
        for old in d.iterdir():
            if old.name.startswith("snapshot_v") and old.name not in keep:
                try:
                    old.unlink()
                except OSError:
                    pass
    except Exception as e:
        logger.warning("写入索引快照失败（不影响本次运行）：%s", str(e)[:120])


def _get_index_data(cfg: Config, S) -> dict:
    """共享加载：同一版本只读一次 MySQL 或一次快照，供 VectorStore 与 BM25Store 共用。"""
    with S() as s:
        row = s.get(Meta, "index_version")
        db_version = int(row.value) if row else 0
    key = f"{cfg.get('_root', '')}#{db_version}"
    with _SNAPSHOT_LOCK:
        cached = _SHARED.get("data")
        if _SHARED.get("key") == key and cached is not None:
            return cached
        t0 = time.perf_counter()
        data = _read_snapshot(cfg, db_version)
        src = "快照"
        if data is None:
            data = _read_chunks_from_db(S)
            src = "MySQL"
            _write_snapshot(cfg, data)
        logger.info("索引数据加载完成（%s，版本 %s，%d 块，%.1fs）", src,
                    data.get("version"), len(data.get("ids", [])), time.perf_counter() - t0)
        _SHARED["key"] = key
        _SHARED["data"] = data
        return data


class _MySQLBase:
    backend = "mysql+numpy(精确检索)"

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.S = session_factory(cfg)
        self.version = -1
        self._last_check = 0.0
        self._lock = threading.RLock()
        self._reloading = False
        self.ids: list[str] = []
        self.texts: list[str] = []
        self.metas: list[dict] = []

    # -- 版本检测 --------------------------------------------------------
    def _db_version(self) -> int:
        with self.S() as s:
            row = s.get(Meta, "index_version")
            return int(row.value) if row else 0

    def maybe_reload(self):
        """最多每 2 秒查一次版本号；发现更新后后台重载，旧索引继续服务直到原子切换。"""
        now = time.time()
        if now - self._last_check < CHECK_INTERVAL:
            return
        self._last_check = now
        try:
            v = self._db_version()
        except Exception as e:  # 数据库抖一下不影响当前请求
            logger.warning("版本检查失败：%s", str(e)[:100])
            return
        if v != self.version:
            with self._lock:
                if self._reloading:
                    return
                self._reloading = True
            threading.Thread(target=self._reload_bg, args=(v,), daemon=True,
                             name=f"{type(self).__name__}-reload").start()

    def _reload_bg(self, target_v: int):
        try:
            self.load()
            logger.info("%s 重载完成：%d 块（版本 %s）", type(self).__name__,
                        len(self.ids), self.version)
        except Exception as e:
            logger.warning("%s 后台重载失败（继续使用旧索引）：%s",
                           type(self).__name__, str(e)[:160])
        finally:
            with self._lock:
                self._reloading = False

    def count(self) -> int:
        return len(self.ids)


class VectorStore(_MySQLBase):
    def __init__(self, cfg: Config):
        super().__init__(cfg)
        self.mat: np.ndarray | None = None
        self.load()

    def load(self):
        data = _get_index_data(self.cfg, self.S)
        ids = list(data["ids"])
        texts = list(data["texts"])
        metas = list(data["metas"])
        with self._lock:
            self.ids, self.texts, self.metas = ids, texts, metas
            self.mat = data["vecs"]
            self.version = int(data["version"])

    def _db_version_in(self, s) -> int:
        row = s.get(Meta, "index_version")
        return int(row.value) if row else 0

    def query(self, embedding, n: int, where: dict | None = None) -> list[dict]:
        with self._lock:
            mat, ids, texts, metas = self.mat, self.ids, self.texts, self.metas
        if mat is None or not ids:
            return []
        q = np.asarray(embedding, dtype=np.float32)
        sims = mat @ q
        order = np.argsort(-sims)
        out = []
        for i in order:
            m = metas[i]
            if not _where_match(m, where):
                continue
            out.append({"id": ids[i], "text": texts[i], "meta": m,
                        "distance": float(1 - sims[i])})
            if len(out) >= n:
                break
        return out

    # -- 写入 ------------------------------------------------------------
    def _vector_rows(self, ids, texts, metas, embeddings, toks_list):
        """构造待插入的 ChunkRow 列表（自动补 documents 记录）。"""
        rows = []
        doc_cache: dict[str, int] = {}
        now = datetime.now()
        with self.S() as s:
            for i, (cid, text, meta, emb, toks) in enumerate(
                    zip(ids, texts, metas, embeddings, toks_list)):
                source = meta.get("source", "")
                doc_id = doc_cache.get(source)
                if doc_id is None:
                    doc = s.execute(select(Document).where(Document.source_key == source)).scalar_one_or_none()
                    if doc is None:
                        doc = Document(
                            filename=meta.get("file", ""), stored_path=source,
                            source_key=source, vendor=meta.get("vendor", "general"),
                            doc_type=meta.get("doc_type", "手册"),
                            version=str(meta.get("version", "-")),
                            size_bytes=0, sha256=meta.get("sha256", ""),
                            chunks_count=0, status="done", created_at=now, updated_at=now,
                        )
                        s.add(doc)
                        s.flush()
                    doc_id = doc.id
                    doc_cache[source] = doc_id
                rows.append(ChunkRow(
                    id=cid[:32], doc_id=doc_id, seq=i,
                    text=text,
                    heading_path=meta.get("heading_path", "") or "",
                    page=int(meta.get("page") or 0),
                    page_end=int(meta.get("page_end") or meta.get("page") or 0),
                    kind=meta.get("kind", "text") or "text",
                    is_command=bool(meta.get("is_command", False)),
                    chars=int(meta.get("chars") or len(text)),
                    source=source, file=meta.get("file", ""),
                    vendor=meta.get("vendor", "general"),
                    doc_type=meta.get("doc_type", "手册"),
                    version=str(meta.get("version", "-")),
                    embedding=encode_vec(emb),
                    tokens=json.dumps(toks, ensure_ascii=False),
                    created_at=now,
                ))
            # 更新 documents.chunks_count
            for source, doc_id in doc_cache.items():
                n = s.scalar(select(func.count()).select_from(ChunkRow).where(ChunkRow.doc_id == doc_id)) or 0
                doc = s.get(Document, doc_id)
                if doc:
                    doc.chunks_count = int(n) + sum(1 for m in metas if m.get("source") == source)
            return rows

    def add(self, ids, embeddings, documents, metadatas, batch: int = 512, save: bool = True):
        keep_phrases = self.cfg.get_path("tokenizer.keep_phrases", True)
        max_words = self.cfg.get_path("tokenizer.phrase_max_words", 4)
        toks_list = [tokenize(t, keep_phrases, max_words) for t in documents]
        rows = self._vector_rows(ids, documents, metadatas, embeddings, toks_list)
        with self.S() as s:
            for i in range(0, len(rows), batch):
                s.add_all(rows[i:i + batch])
                s.flush()
            s.commit()
            # 更新文档块数（按实际计数）
            doc_ids = {r.doc_id for r in rows}
            for did in doc_ids:
                doc = s.get(Document, did)
                if doc:
                    doc.chunks_count = int(s.scalar(
                        select(func.count()).select_from(ChunkRow).where(ChunkRow.doc_id == did)) or 0)
            s.commit()
        # 增量更新内存
        with self._lock:
            self.ids.extend(ids)
            self.texts.extend(documents)
            self.metas.extend(metadatas)
            new_mat = np.asarray(embeddings, dtype=np.float32)
            self.mat = new_mat if self.mat is None or not len(self.mat) else np.vstack([self.mat, new_mat])
            self.version = self._db_version()
        bump_index_version(self.cfg)
        self.version = self._db_version()

    def delete_source(self, source: str) -> int:
        with self.S() as s:
            ids = [r[0] for r in s.execute(select(ChunkRow.id).where(ChunkRow.source == source)).all()]
            if ids:
                s.execute(delete(ChunkRow).where(ChunkRow.source == source))
            s.execute(delete(Document).where(Document.source_key == source))
            s.commit()
            new_ver = bump_index_version(self.cfg)
        keep = [i for i, m in enumerate(self.metas) if m.get("source") != source]
        with self._lock:
            self.ids = [self.ids[i] for i in keep]
            self.texts = [self.texts[i] for i in keep]
            self.metas = [self.metas[i] for i in keep]
            self.mat = self.mat[keep] if self.mat is not None and len(keep) else None
            self.version = new_ver
        return len(ids)

    def reset(self):
        with self.S() as s:
            s.execute(delete(ChunkRow))
            s.execute(delete(Document))
            s.commit()
            new_ver = bump_index_version(self.cfg)
        with self._lock:
            self.ids, self.texts, self.metas, self.mat = [], [], [], None
            self.version = new_ver

    def all_metadatas(self) -> list[dict]:
        return list(self.metas)

    def source_counts(self) -> dict[str, int]:
        counter: dict[str, int] = {}
        for m in self.metas:
            s = m.get("source", "?")
            counter[s] = counter.get(s, 0) + 1
        return counter

    def persist(self):
        pass  # 已直写 MySQL，无需落盘


class BM25Store(_MySQLBase):
    def __init__(self, cfg: Config):
        super().__init__(cfg)
        self.tokens: list[list[str]] = []
        self.bm25 = None
        self.load()

    def load(self):
        data = _get_index_data(self.cfg, self.S)
        ids = list(data["ids"])
        texts = list(data["texts"])
        metas = list(data["metas"])
        toks = list(data["tokens"])
        from rank_bm25 import BM25Okapi
        bm25 = BM25Okapi(toks) if toks else None
        with self._lock:
            self.ids, self.texts, self.metas, self.tokens = ids, texts, metas, toks
            self.bm25 = bm25
            self.version = int(data["version"])

    def _db_version_in(self, s) -> int:
        row = s.get(Meta, "index_version")
        return int(row.value) if row else 0

    def query(self, query_tokens: list[str], n: int, where: dict | None = None) -> list[dict]:
        with self._lock:
            bm25, ids, texts, metas = self.bm25, self.ids, self.texts, self.metas
        if not bm25:
            return []
        scores = bm25.get_scores(query_tokens)
        order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
        out = []
        for i in order:
            m = metas[i]
            if not _where_match(m, where):
                continue
            out.append({"id": ids[i], "text": texts[i],
                        "meta": m, "score": float(scores[i])})
            if len(out) >= n:
                break
        return out

    def add(self, chunks: list[Chunk], tokenizer):
        for c in chunks:
            self.ids.append(c.meta["id"])
            self.texts.append(c.text)
            self.metas.append(c.meta)
            self.tokens.append(tokenizer(c.text))
        from rank_bm25 import BM25Okapi
        with self._lock:
            self.bm25 = BM25Okapi(self.tokens) if self.tokens else None

    def delete_source(self, source: str):
        keep = [i for i, m in enumerate(self.metas) if m.get("source") != source]
        with self._lock:
            self.ids = [self.ids[i] for i in keep]
            self.texts = [self.texts[i] for i in keep]
            self.metas = [self.metas[i] for i in keep]
            self.tokens = [self.tokens[i] for i in keep]
            from rank_bm25 import BM25Okapi
            self.bm25 = BM25Okapi(self.tokens) if self.tokens else None

    def reset(self):
        with self._lock:
            self.ids, self.texts, self.metas, self.tokens = [], [], [], []
            self.bm25 = None

    def save(self):
        pass
