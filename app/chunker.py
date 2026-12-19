"""结构化分块。

规则（对应开题报告 2.2-1）：
  1. 先按标题层级切分，每个片段记录标题路径，如「路由配置 > OSPF > 区域配置」；
  2. 正文超过 max_chars（默认 800）按句切分，相邻块重叠 overlap_chars（初设 120）；
  3. 命令/配置块整块保留，不受 800 字限制；超过 hard_max_chars（默认 1600）
     时按命令条目边界二次切分，子块继承标题与页码。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from .parsers import Block, Document
from .textutil import is_command_line, sha1_short

_SENT_SPLIT = re.compile(r"(?<=[。！？；\.\!\?;])\s*")


@dataclass
class Chunk:
    text: str
    embed_text: str
    meta: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.meta["id"]


def _split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENT_SPLIT.split(text) if p.strip()]
    return parts or [text]


def split_long_text(text: str, max_chars: int, overlap: int) -> list[str]:
    """按句切分并加重叠。"""
    if len(text) <= max_chars:
        return [text]
    sents = _split_sentences(text)
    out: list[str] = []
    cur = ""
    for s in sents:
        if len(s) > max_chars:  # 单句超长，硬切
            if cur:
                out.append(cur)
                cur = ""
            step = max(1, max_chars - overlap)
            for i in range(0, len(s), step):
                out.append(s[i:i + max_chars])
            continue
        if len(cur) + len(s) + 1 <= max_chars:
            cur = f"{cur}{s}" if not cur else f"{cur} {s}"
        else:
            if cur:
                out.append(cur)
            tail = cur[-overlap:] if overlap and cur else ""
            cur = (tail + " " + s).strip() if tail else s
    if cur:
        out.append(cur)
    return out


def _split_command_block(text: str, hard_max: int) -> list[str]:
    """按命令边界切分超长命令块：优先在空行/新提示符处断开。"""
    if len(text) <= hard_max:
        return [text]
    lines = text.splitlines()
    pieces: list[str] = []
    cur: list[str] = []
    size = 0
    for ln in lines:
        # 新命令起始且当前块已超过硬上限的一半时断块
        if cur and is_command_line(ln) and size > hard_max * 0.5:
            pieces.append("\n".join(cur))
            cur, size = [], 0
        cur.append(ln)
        size += len(ln) + 1
        if size >= hard_max:
            pieces.append("\n".join(cur))
            cur, size = [], 0
    if cur:
        pieces.append("\n".join(cur))
    return [p for p in pieces if p.strip()]


def chunk_document(doc: Document, cfg: dict) -> list[Chunk]:
    ccfg = cfg.get("chunk", {})
    max_chars = int(ccfg.get("max_chars", 800))
    overlap = int(ccfg.get("overlap_chars", 120))
    hard_max = int(ccfg.get("hard_max_chars", 1600))
    min_chars = int(ccfg.get("min_chars", 60))
    prepend = bool(ccfg.get("prepend_heading", True))
    sep = ccfg.get("heading_sep", " > ")

    meta_base = doc.meta.copy()
    heading_stack: list[tuple[int, str]] = []
    chunks: list[Chunk] = []

    def heading_path() -> str:
        return sep.join(t for _, t in heading_stack)

    def emit(text: str, kind: str, page: int, page_end: int):
        text = text.strip()
        if not text:
            return
        hp = heading_path()
        if prepend and hp:
            embed_text = f"{hp}{sep}{text}"
        else:
            embed_text = text
        # 序号参与哈希：同一页同一标题下出现重复文字时也不会撞 id
        cid = sha1_short(f"{doc.path}|{page}|{hp}|{len(chunks)}|{text[:80]}")
        chunks.append(Chunk(
            text=text,
            embed_text=embed_text,
            meta={
                **meta_base,
                "id": cid,
                "heading_path": hp,
                "page": page,
                "page_end": page_end,
                "kind": kind,
                "is_command": kind == "command",
                "chars": len(text),
            },
        ))

    buf: list[str] = []
    buf_page = 0
    buf_page_end = 0

    def flush_buf():
        nonlocal buf, buf_page, buf_page_end
        if not buf:
            return
        text = "\n".join(buf).strip()
        buf = []
        for piece in split_long_text(text, max_chars, overlap):
            emit(piece, "text", buf_page, buf_page_end)

    for b in doc.blocks:
        if b.type == "heading":
            flush_buf()
            while heading_stack and heading_stack[-1][0] >= b.level:
                heading_stack.pop()
            heading_stack.append((b.level, b.text))
            continue

        if b.type == "command":
            # 把紧邻的步骤说明带上，命令块才有"这一步在做什么"的上下文
            ctx = ""
            if buf:
                joined = "\n".join(buf).strip()
                if len(joined) <= 160:
                    # 短说明直接随命令块一起走，不再单独成块
                    ctx = joined
                    buf = []
                else:
                    flush_buf()
            for i, piece in enumerate(_split_command_block(b.text, hard_max)):
                text = f"{ctx}\n{piece}" if (ctx and i == 0) else piece
                emit(text, "command", b.page, b.page)
            continue

        # 正文 / 代码
        if buf and (len("\n".join(buf)) + len(b.text) > max_chars):
            flush_buf()
        if not buf:
            buf_page = b.page
        buf_page_end = b.page
        if len(b.text) > max_chars:
            flush_buf()
            for piece in split_long_text(b.text, max_chars, overlap):
                emit(piece, "text", b.page, b.page)
            continue
        buf.append(b.text)

    flush_buf()

    # 后处理：同一标题下的相邻正文块合并（不超过 max_chars）；
    # 相邻命令块合并成一段配置过程（不超过 hard_max）；去掉零碎噪声与重复命令
    merged: list[Chunk] = []
    seen_small: set[tuple[str, str]] = set()
    for c in chunks:
        if _is_noise(c):
            continue
        # 同一来源里重复出现的小命令块（如反复出现的 "Device# end"）只保留一次
        if c.meta["chars"] <= 200:
            key = (c.meta.get("source", ""), c.text.strip())
            if key in seen_small:
                continue
            seen_small.add(key)
        if (merged and c.meta["is_command"] and merged[-1].meta["is_command"]
                and merged[-1].meta["heading_path"] == c.meta["heading_path"]
                and merged[-1].meta["chars"] + c.meta["chars"] + 1 <= hard_max):
            prev = merged[-1]
            prev.text = f"{prev.text}\n{c.text}"
            prev.meta["chars"] = len(prev.text)
            prev.meta["page_end"] = c.meta["page_end"]
            prev.embed_text = (f"{prev.meta['heading_path']}{sep}{prev.text}"
                               if prev.meta["heading_path"] else prev.text)
            continue
        if (merged and not c.meta["is_command"] and not merged[-1].meta["is_command"]
                and merged[-1].meta["heading_path"] == c.meta["heading_path"]
                and merged[-1].meta["chars"] + c.meta["chars"] + 1 <= max_chars):
            prev = merged[-1]
            prev.text = f"{prev.text}\n{c.text}"
            prev.meta["chars"] = len(prev.text)
            prev.meta["page_end"] = c.meta["page_end"]
            prev.embed_text = (f"{prev.meta['heading_path']}{sep}{prev.text}"
                               if prev.meta["heading_path"] else prev.text)
            continue
        merged.append(c)
    return merged


def _is_noise(c: Chunk) -> bool:
    """丢弃版权页、图表占位等无检索价值的短块。"""
    t = c.text.strip()
    if c.meta["is_command"]:
        return len(t) < 4
    if len(t) >= 30:
        return False
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", t))
    words = len(re.findall(r"[A-Za-z]{2,}", t))
    return not (has_cjk or words >= 3)
