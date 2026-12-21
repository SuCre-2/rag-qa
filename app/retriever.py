"""混合检索：BM25 + 向量，并行召回后按 RRF 融合。

对应开题报告 2.2-3）：
  * 两路各取前 20；
  * RRF 的 k 取 60；
  * 融合后保留前 5 作为上下文；
  * 不叠加交叉编码器重排。
"""
from __future__ import annotations

import logging
import re

from .config import Config
from .embedder import Embedder
from .query_rewrite import expand_for_vendor, expand_query
from .stores import BM25Store, VectorStore
from .textutil import tokenize

logger = logging.getLogger(__name__)


class HybridRetriever:
    def __init__(self, cfg: Config, embedder: Embedder,
                 vectors: VectorStore, bm25: BM25Store):
        self.cfg = cfg
        self.embedder = embedder
        self.vectors = vectors
        self.bm25 = bm25
        rcfg = cfg.get("retrieval", {})
        self.bm25_top_k = int(rcfg.get("bm25_top_k", 20))
        self.vector_top_k = int(rcfg.get("vector_top_k", 20))
        self.rrf_k = int(rcfg.get("rrf_k", 60))
        self.final_top_k = int(rcfg.get("final_top_k", 5))
        self.command_boost = float(rcfg.get("command_boost", 1.0))
        tcfg = cfg.get("tokenizer", {})
        self.keep_phrases = bool(tcfg.get("keep_phrases", True))
        self.phrase_max_words = int(tcfg.get("phrase_max_words", 4))
        self.max_query_terms = int(tcfg.get("max_query_terms", 30))
        self.auto_vendor = bool(rcfg.get("auto_vendor_filter", True))
        self.rewrite_query = bool(rcfg.get("query_rewrite", True))
        self.split_cross_vendor = bool(rcfg.get("split_cross_vendor", True))
        self.command_multi_vendor = bool(rcfg.get("command_multi_vendor", True))
        self.vendor_pool = int(rcfg.get("vendor_pool", 20))
        self.cross_vendor_pool = int(rcfg.get("cross_vendor_pool", 30))
        self.all_vendors = rcfg.get("all_vendors", ["cisco", "huawei", "h3c", "general"])
        self.command_intent_boost = float(rcfg.get("command_intent_boost", 1.0))
        # 命中块向左右扩展相邻块，补回被切开的命令上下文（0 = 关闭）
        self.neighbor_expand = int(rcfg.get("neighbor_expand", 1))
        self._title_cache_ver = None
        self._title_cache_files: list[str] = []

    def _balanced_by_vendor(self, query: str, vendors: list[str], per: int,
                            k: int, boost: float | None) -> list[dict]:
        """一次召回，再按厂商分摊名额。

        只跑 1 次 BM25 + 1 次向量（而不是每厂商各跑一遍），把每家的前 per 条
        分别做 RRF，避免单一厂商的语料量把其他厂商挤出去。
        """
        q_union = query
        for v in vendors:
            extra = expand_for_vendor(query, v)
            if extra != query:
                q_union += " " + extra.replace(query, "").strip()
        pool = max(self.vendor_pool * 4, 100)
        b = self.search_bm25(q_union, pool)
        vec = self.search_vector(query, pool)

        by_vendor_b: dict[str, list] = {}
        by_vendor_v: dict[str, list] = {}
        for h in b:
            by_vendor_b.setdefault(h["meta"].get("vendor", ""), []).append(h)
        for h in vec:
            by_vendor_v.setdefault(h["meta"].get("vendor", ""), []).append(h)

        combined: list[dict] = []
        for v in vendors:
            bv = by_vendor_b.get(v, [])[:per]
            vv = by_vendor_v.get(v, [])[:per]
            combined.extend(self.rrf_fuse(bv, vv, per, boost, query))
        combined.sort(key=lambda x: x["rrf"], reverse=True)
        return combined[:k]

    def expand_neighbors(self, hits: list[dict], span: int = 1) -> list[dict]:
        """命令块往往被切得很碎，取回相邻块拼在一起，答案里才有完整配置过程。"""
        index = {i: n for n, i in enumerate(self.bm25.ids)}
        out = []
        for h in hits:
            i = index.get(h["id"])
            parts = [h["text"]]
            if i is not None:
                page = int(h["meta"].get("page") or 0)
                for j in range(max(0, i - span), min(len(self.bm25.ids), i + span + 1)):
                    if j == i:
                        continue
                    m = self.bm25.metas[j]
                    if m.get("source") != h["meta"].get("source"):
                        continue
                    if abs(int(m.get("page") or 0) - page) > 1:
                        continue
                    if self.bm25.texts[j] in parts:
                        continue
                    # 标出补进来的相邻片段，避免读起来像原文被截断
                    parts.append(f"〔相邻片段〕{self.bm25.texts[j]}")
            out.append({**h, "text": "\n".join(parts)})
        return out

    # -- 查询意图 --------------------------------------------------------
    _VENDOR_WORDS = {
        "cisco": ("思科", "cisco"),
        "huawei": ("华为", "huawei"),
        "h3c": ("h3c", "华三"),
    }
    _CMD_HINTS = ("命令", "怎么配", "配置", "命令行", "步骤", "怎么写", "如何配")

    @classmethod
    def infer_vendor(cls, q: str) -> str | None:
        """问题里只提到一个厂商时，自动收窄到该厂商；提到多个则不过滤。"""
        found = cls.infer_vendors(q)
        return found[0] if len(found) == 1 else None

    @classmethod
    def infer_vendors(cls, q: str) -> list[str]:
        low = q.lower()
        return [v for v, words in cls._VENDOR_WORDS.items()
                if any(w in low for w in words)]

    @classmethod
    def is_command_intent(cls, q: str) -> bool:
        return any(h in q for h in cls._CMD_HINTS)

    # -- 关键词检索 ------------------------------------------------------
    def search_bm25(self, query: str, top_k: int | None = None,
                    where: dict | None = None) -> list[dict]:
        # 中文提问先映射成英文命令词，否则与英文手册字面对不上
        q = expand_query(query) if self.rewrite_query else query
        toks = list(dict.fromkeys(tokenize(q, self.keep_phrases, self.phrase_max_words)))
        # 只保留 IDF 最高的一批词：查询改写会带来很多低区分度词，全量参与打分既慢又吵
        if self.max_query_terms and len(toks) > self.max_query_terms:
            idf = getattr(getattr(self.bm25, "bm25", None), "idf", None)
            if idf:
                toks = sorted(toks, key=lambda t: idf.get(t, 0), reverse=True)[: self.max_query_terms]
            else:
                toks = toks[: self.max_query_terms]
        return self.bm25.query(toks, top_k or self.bm25_top_k, where)

    # -- 向量检索 --------------------------------------------------------
    def search_vector(self, query: str, top_k: int | None = None,
                      where: dict | None = None) -> list[dict]:
        # 与 BM25 一致：先补英文命令词再做向量化，中文提问才能靠近英文命令块
        q = expand_query(query) if self.rewrite_query else query
        emb = self.embedder.encode_query(q)
        return self.vectors.query(emb, top_k or self.vector_top_k, where)

    # -- RRF -------------------------------------------------------------
    @staticmethod
    def _clean_title(text: str) -> str:
        t = text.lower()
        t = re.sub(r"\.(pdf|html?|markdown|md|txt)\s*$", "", t)
        t = re.sub(r"[（(].*?[）)]", "", t)
        return re.sub(r"[^0-9a-z一-鿿]", "", t)

    def rrf_fuse(self, bm25_hits: list[dict], vec_hits: list[dict],
                 top_k: int | None = None, boost: float | None = None,
                 query: str = "") -> list[dict]:
        k = self.rrf_k
        merged: dict[str, dict] = {}
        for rank, h in enumerate(bm25_hits, start=1):
            item = merged.setdefault(h["id"], {**h, "sources": set(), "rrf": 0.0})
            item["rrf"] += 1.0 / (k + rank)
            item["sources"].add("bm25")
            item["bm25_rank"] = rank
        for rank, h in enumerate(vec_hits, start=1):
            item = merged.setdefault(h["id"], {**h, "sources": set(), "rrf": 0.0})
            item["rrf"] += 1.0 / (k + rank)
            item["sources"].add("vector")
            item["vector_rank"] = rank

        items = list(merged.values())
        # 命令块加权：查询里带命令特征时，命令片段上浮
        factor = boost if boost is not None else self.command_boost
        if factor != 1.0:
            for it in items:
                if it.get("meta", {}).get("is_command"):
                    it["rrf"] *= factor
        # 题名/文件名精确提及：问题里点名了某份资料（如《02.实验二、…》），
        # 该资料的片段上浮，避免被大型手册淹没
        qclean = self._clean_title(query) if query else ""
        if qclean:
            for it in items:
                fname = self._clean_title(str(it.get("meta", {}).get("file", "")))
                if self._title_mentioned(fname, qclean):
                    it["rrf"] *= 2.0
        items.sort(key=lambda x: x["rrf"], reverse=True)
        for it in items:
            it["sources"] = sorted(it["sources"])
        return items[: (top_k or self.final_top_k)]

    @staticmethod
    def _title_mentioned(fclean: str, qclean: str) -> bool:
        if not fclean or not qclean:
            return False
        if len(fclean) >= 8 and fclean in qclean:
            return True
        # 拓扑场景卡片用 T01/T02... 这种短编号作为文件名
        if re.fullmatch(r"t\d{2}", fclean) and fclean in qclean:
            return True
        return False

    # -- 对外 ------------------------------------------------------------
    def _match_title_files(self, query: str) -> list[str]:
        """找出问题里点名的资料（书名/长文件名，或 T01 这类拓扑卡片编号）。"""
        qclean = self._clean_title(query)
        if not qclean:
            return []
        if self._title_cache_ver != self.bm25.version:
            seen: set[str] = set()
            files: list[str] = []
            for m in self.bm25.metas:
                fn = str(m.get("file", ""))
                if fn not in seen:
                    seen.add(fn)
                    files.append(fn)
            self._title_cache_files = files
            self._title_cache_ver = self.bm25.version
        matched: list[str] = []
        for fn in self._title_cache_files:
            fclean = self._clean_title(fn)
            if self._title_mentioned(fclean, qclean):
                matched.append(fn)
        return matched

    def retrieve(self, query: str, top_k: int | None = None,
                 vendor: str | None = None, return_ranked: bool = False):
        k0 = top_k or self.final_top_k
        # 问题明确点名了某份资料时，先在该资料内部检索，避免被海量手册淹没
        title_files = self._match_title_files(query)
        if title_files:
            where_t = {"file": title_files}
            b0 = self.search_bm25(query, where=where_t)
            v0 = self.search_vector(query, where=where_t)
            fused0 = self.rrf_fuse(b0, v0, k0, None, query)
            if fused0:
                if self.neighbor_expand > 0:
                    fused0 = self.expand_neighbors(fused0, self.neighbor_expand)
                if return_ranked:
                    return fused0, b0, v0
                return fused0
        where = None
        if self.cfg.get_path("retrieval.vendor_filter", True):
            if vendor and vendor != "all":
                where = {"vendor": vendor}
            elif self.auto_vendor:
                # 问题里点名了单一厂商（如"思科"），自动收窄到该厂商 + 通用资料，
                # 通用资料里的教材/实验场景（vendor=general）不应被过滤掉
                guessed = self.infer_vendor(query)
                if guessed:
                    where = {"vendor": [guessed, "general"]}
        boost = self.command_intent_boost if self.is_command_intent(query) else None
        vendors = self.infer_vendors(query)
        k = top_k or self.final_top_k

        b = None
        if not where and len(vendors) >= 2 and self.split_cross_vendor:
            fused = self._balanced_by_vendor(query, vendors, max(2, k // 2), k, boost)
        elif not where and self.is_command_intent(query) and self.command_multi_vendor:
            fused = self._balanced_by_vendor(query, self.all_vendors, 2, k, boost)
        else:
            b = self.search_bm25(query, where=where)
            v = self.search_vector(query, where=where)
            fused = self.rrf_fuse(b, v, top_k, boost, query)
        # 关键词精确命中保护：BM25 第 1 名若未进融合结果，补入首位，
        # 避免只在单路命中的短资料被双路重叠的大型手册挤掉（复用已算好的 b）
        try:
            top_b = b[:1] if b is not None else self.search_bm25(query, 1, where)
        except Exception:
            top_b = []
        if top_b and all(h["id"] != top_b[0]["id"] for h in fused):
            fused = ([top_b[0]] + fused)[:k]
        if self.neighbor_expand > 0:
            fused = self.expand_neighbors(fused, self.neighbor_expand)
        if return_ranked:
            return fused, b, v
        return fused
