"""向量化：BGE-M3（初设），缺失时自动回退到本地已缓存的中英/中文小模型。

开题报告指定 BGE-M3（1024 维）。若模型尚未下载，系统不会直接报错，
而是回退并打印提示，保证任何时候都能跑起来；执行
`python scripts/download_model.py` 可补齐 BGE-M3，之后自动优先使用。
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Sequence

logger = logging.getLogger(__name__)

# 回退顺序：多语言小模型（中英混排最稳）→ 中文小模型
FALLBACKS = [
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    "BAAI/bge-small-zh-v1.5",
]


class Embedder:
    def __init__(self, cfg: dict):
        ecfg = cfg.get("embedding", {})
        self.requested = ecfg.get("model", "auto")
        self.device = self._pick_device(ecfg.get("device", "auto"))
        self.batch_size = int(ecfg.get("batch_size", 16))
        self.normalize = bool(ecfg.get("normalize", True))
        self.instruction = ecfg.get("query_instruction", "")
        self._encode_sem = threading.BoundedSemaphore(
            max(1, int(ecfg.get("max_concurrent_queries", 4))))
        self._qcache: dict[str, list[float]] = {}
        self._qcache_lock = threading.Lock()
        self.model_name, self.dim, self.model = self._load()

    # -- 设备 ------------------------------------------------------------
    @staticmethod
    def _pick_device(pref: str) -> str:
        if pref and pref != "auto":
            return pref
        try:
            import torch
            return "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            return "cpu"

    # -- 模型加载 --------------------------------------------------------
    def _try_load(self, name: str):
        from sentence_transformers import SentenceTransformer
        m = SentenceTransformer(name, device=self.device)
        get_dim = getattr(m, "get_embedding_dimension", None) or m.get_sentence_embedding_dimension
        return m, get_dim()

    def _load(self):
        candidates: list[str] = []
        if self.requested != "auto":
            candidates.append(self.requested)
        else:
            candidates.append("BAAI/bge-m3")
        candidates += [c for c in FALLBACKS if c not in candidates]

        last_err = None
        for name in candidates:
            try:
                model, dim = self._try_load(name)
                if name != (self.requested if self.requested != "auto" else "BAAI/bge-m3"):
                    logger.warning("嵌入模型回退：%s → %s（%d 维）", self.requested, name, dim)
                else:
                    logger.info("嵌入模型：%s（%d 维，%s）", name, dim, self.device)
                return name, dim, model
            except Exception as e:  # 模型缺失 / 网络不可用
                last_err = e
                logger.warning("加载嵌入模型失败 %s：%s", name, str(e)[:120])
        raise RuntimeError(f"没有可用的嵌入模型：{last_err}")

    # -- 编码 ------------------------------------------------------------
    def encode_docs(self, texts: Sequence[str]) -> list[list[float]]:
        vecs = self.model.encode(
            list(texts), batch_size=self.batch_size,
            normalize_embeddings=self.normalize, show_progress_bar=False,
        )
        return [v.tolist() for v in vecs]

    def encode_query(self, text: str) -> list[float]:
        q = (self.instruction + text) if self.instruction else text
        with self._qcache_lock:
            hit = self._qcache.get(q)
        if hit is not None:
            return hit
        with self._encode_sem:
            v = self.model.encode([q], normalize_embeddings=self.normalize,
                                  show_progress_bar=False)[0]
        out = v.tolist()
        with self._qcache_lock:
            if len(self._qcache) >= 512:
                self._qcache.clear()
            self._qcache[q] = out
        return out

    @property
    def effective_name(self) -> str:
        return os.path.basename(self.model_name.rstrip("/"))
