"""答案生成：DeepSeek 流式输出 + 引用编号 + 无 Key 时的抽取式降级。"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Iterator

from .config import Config

logger = logging.getLogger(__name__)


def build_context(hits: list[dict], max_chars: int) -> tuple[str, list[dict]]:
    """按 RRF 分数从高到低拼接上下文；超预算时从低分片段开始丢弃。"""
    used: list[dict] = []
    parts: list[str] = []
    total = 0
    for i, h in enumerate(hits, start=1):
        m = h.get("meta", {})
        head = (f"[{i}] 来源：{Path(m.get('source', '?')).name}"
                f"｜标题：{m.get('heading_path') or '（无）'}"
                f"｜页码：{m.get('page', '?')}"
                f"｜厂商：{m.get('vendor', '?')}")
        body = h["text"]
        piece = f"{head}\n{body}"
        if total + len(piece) > max_chars and used:
            break
        parts.append(piece)
        used.append(h)
        total += len(piece)
    return "\n\n---\n\n".join(parts), used


def format_sources(hits: list[dict]) -> list[dict]:
    out = []
    for i, h in enumerate(hits, start=1):
        m = h.get("meta", {})
        out.append({
            "index": i,
            "id": h["id"],
            "source": m.get("source", ""),
            "file": Path(m.get("source", "")).name,
            "vendor": m.get("vendor", ""),
            "doc_type": m.get("doc_type", ""),
            "version": m.get("version", ""),
            "page": m.get("page", 0),
            "page_end": m.get("page_end", m.get("page", 0)),
            "heading_path": m.get("heading_path", ""),
            "text": h["text"],
            "score": round(h.get("rrf", 0.0), 6),
            "sources": h.get("sources", []),
            "is_command": bool(m.get("is_command", False)),
        })
    return out


class Generator:
    def __init__(self, cfg: Config):
        gcfg = cfg.get("generation", {})
        self.cfg = cfg
        self.temperature = float(gcfg.get("temperature", 0.2))
        self.max_tokens = int(gcfg.get("max_tokens", 1200))
        self.max_context_chars = int(gcfg.get("max_context_chars", 6000))
        self.api_key = gcfg.get("api_key") or ""
        self.base_url = gcfg.get("base_url", "https://api.deepseek.com")
        self.model = gcfg.get("model", "deepseek-chat")
        self.timeout = float(gcfg.get("timeout_s", 60))
        self.rag_prompt = self._read(gcfg.get("system_prompt_file", "app/prompts/system_rag.txt"))
        self.no_rag_prompt = self._read(
            gcfg.get("system_prompt_file_no_rag", "app/prompts/system_no_rag.txt"))
        self.client = None
        self.aclient = None
        if self.api_key:
            from openai import AsyncOpenAI, OpenAI
            self.client = OpenAI(api_key=self.api_key, base_url=self.base_url,
                                 timeout=self.timeout)
            self.aclient = AsyncOpenAI(api_key=self.api_key, base_url=self.base_url,
                                       timeout=self.timeout)
            logger.info("生成模型：%s（%s）", self.model, self.base_url)
        else:
            logger.warning("未配置 DEEPSEEK_API_KEY，问答将使用抽取式降级模式")

    def _read(self, rel: str) -> str:
        p = Path(rel)
        if not p.is_absolute():
            p = Path(self.cfg["_root"]) / rel
        return p.read_text(encoding="utf-8")

    # ------------------------------------------------------------------
    def stream(self, question: str, hits: list[dict], use_rag: bool = True,
               vendor: str | None = None, history: list[dict] | None = None) -> Iterator[str]:
        if not use_rag:
            if self.client is None:
                yield ("未配置 DEEPSEEK_API_KEY，对照组（不检索直接作答）不可用。"
                       "请在 .env 中填入 Key 后重启服务。")
                return
            yield from self._stream_llm(self.no_rag_prompt, question, history)
            return
        if not hits:
            yield "资料中未找到相关内容：知识库中没有检索到与问题相关的片段。"
            return
        context, used = build_context(hits, self.max_context_chars)
        user = self._rag_user_prompt(question, context, vendor)
        if self.client is None:
            yield self._extractive(used, question)
            return
        yield from self._stream_llm(self.rag_prompt, user, history)

    def _rag_user_prompt(self, q: str, context: str, vendor: str | None) -> str:
        v = vendor if vendor and vendor != "all" else "全部厂商"
        return (f"【问题】{q}\n"
                f"【厂商范围】{v}\n\n"
                f"【参考资料】\n{context}\n\n"
                f"请依据以上资料回答，并在每条结论后标注来源编号。")

    def _stream_llm(self, system: str, user: str, history: list[dict] | None = None,
                    retries: int = 2) -> Iterator[str]:
        msgs = [{"role": "system", "content": system}]
        for h in (history or [])[-6:]:
            role = "assistant" if h.get("role") in ("ai", "assistant") else "user"
            content = h.get("text") or h.get("content") or ""
            if content:
                msgs.append({"role": role, "content": content})
        msgs.append({"role": "user", "content": user})
        for attempt in range(1, retries + 1):
            yielded = False
            try:
                resp = self.client.chat.completions.create(
                    model=self.model,
                    messages=msgs,
                    temperature=self.temperature,
                    max_tokens=self.max_tokens,
                    stream=True,
                )
                for chunk in resp:
                    delta = chunk.choices[0].delta.content if chunk.choices else None
                    if delta:
                        yielded = True
                        yield delta
                return
            except Exception as e:
                logger.warning("调用模型失败（第 %d/%d 次）：%s", attempt, retries, str(e)[:160])
                if yielded or attempt == retries:
                    yield ("\n\n[生成中断] 调用 DeepSeek 失败："
                           f"{type(e).__name__}。检索结果仍可查看，请稍后重试。")
                    return
                time.sleep(1.5 * attempt)

    def _extractive(self, hits: list[dict], question: str) -> str:
        """离线降级：把最相关的片段整理成可读答案，并明确标注模式。"""
        lines = ["（当前为离线抽取模式：未配置 DeepSeek API Key，"
                 "以下内容直接摘自检索到的资料，未经过语言模型改写。）", ""]
        for i, h in enumerate(hits[:3], start=1):
            m = h.get("meta", {})
            lines.append(f"**[{i}] {m.get('heading_path') or Path(m.get('source','')).name}**"
                         f"（{Path(m.get('source','')).name} 第 {m.get('page','?')} 页）")
            text = h["text"].strip()
            if m.get("is_command"):
                lines.append("```")
                lines.append(text)
                lines.append("```")
            else:
                lines.append(text[:600] + ("…" if len(text) > 600 else ""))
            lines.append("")
        lines.append("提示：配置 API Key 后，系统会依据上述片段生成结构化答案并标注来源。")
        return "\n".join(lines)


    # ------------------------------------------------------------------
    # 异步流式（FastAPI 用；不占用线程池）
    # ------------------------------------------------------------------
    async def astream(self, question: str, hits: list[dict], use_rag: bool = True,
                      vendor: str | None = None, history: list[dict] | None = None):
        if not use_rag:
            if self.aclient is None:
                yield ("未配置 DEEPSEEK_API_KEY，对照组（不检索直接作答）不可用。"
                       "请在 .env 中填入 Key 后重启服务。")
                return
            async for d in self._astream_llm(self.no_rag_prompt, question, history):
                yield d
            return
        if not hits:
            yield "资料中未找到相关内容：知识库中没有检索到与问题相关的片段。"
            return
        context, used = build_context(hits, self.max_context_chars)
        user = self._rag_user_prompt(question, context, vendor)
        if self.aclient is None:
            yield self._extractive(used, question)
            return
        async for d in self._astream_llm(self.rag_prompt, user, history):
            yield d

    def _build_msgs(self, system: str, user: str, history: list[dict] | None):
        msgs = [{"role": "system", "content": system}]
        for h in (history or [])[-6:]:
            role = "assistant" if h.get("role") in ("ai", "assistant") else "user"
            content = h.get("text") or h.get("content") or ""
            if content:
                msgs.append({"role": role, "content": content})
        msgs.append({"role": "user", "content": user})
        return msgs

    async def _astream_llm(self, system: str, user: str,
                           history: list[dict] | None = None, retries: int = 2):
        msgs = self._build_msgs(system, user, history)
        for attempt in range(1, retries + 1):
            yielded = False
            try:
                resp = await self.aclient.chat.completions.create(
                    model=self.model, messages=msgs,
                    temperature=self.temperature, max_tokens=self.max_tokens, stream=True,
                )
                async for chunk in resp:
                    delta = chunk.choices[0].delta.content if chunk.choices else None
                    if delta:
                        yielded = True
                        yield delta
                return
            except Exception as e:
                logger.warning("调用模型失败（第 %d/%d 次）：%s", attempt, retries, str(e)[:160])
                if yielded or attempt == retries:
                    yield ("\n\n[生成中断] 调用 DeepSeek 失败："
                           f"{type(e).__name__}。检索结果仍可查看，请稍后重试。")
                    return
                await asyncio.sleep(1.5 * attempt)
