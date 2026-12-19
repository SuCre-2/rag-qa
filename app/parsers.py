"""多格式解析：PDF / HTML / Markdown / 纯文本 → 统一的块序列。

块类型：
  heading  标题（带 level）
  para     正文段落
  command  命令/配置块（整块保留，不按 800 字切）
  code     代码块（Markdown 围栏）
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable

import fitz  # PyMuPDF

from .textutil import (clean_lines, is_command_continuation, is_command_line,
                       is_junk_line, is_page_number, is_toc_line, normalize_text)


@dataclass
class Block:
    type: str                 # heading / para / command / code
    text: str
    page: int = 0
    level: int = 0            # heading 用；command 用 0


@dataclass
class Document:
    path: Path
    blocks: list[Block] = field(default_factory=list)
    meta: dict = field(default_factory=dict)


# --------------------------------------------------------------------------
# 行 → 块（PDF / TXT 共用）
# --------------------------------------------------------------------------
def _looks_like_wrapped_command(t: str) -> bool:
    """判断是否为上一条命令被 PDF 折行后的续行。"""
    t = t.strip()
    if not t or len(t) > 40 or "," in t:
        return False
    if t[0].isupper() or re.search(r"[\u4e00-\u9fff]", t):
        return False
    if t.endswith((".", ":", "。", "：")):
        return False
    if t.startswith(("Step", "Note", "Example", "Tip", "Caution")):
        return False
    # 续行是命令片段，词很少（native vlan 200 / allowed vlan 10）
    if len(t.split()) > 3:
        return False
    return bool(re.match(r"^[a-z0-9{\(\[]", t))


def _looks_like_heading(t: str) -> bool:
    """排除被折断的残句：如 "Switches)"、以逗号结尾的半句、纯符号。"""
    t = t.strip()
    if len(t) < 3:
        return False
    if t[0].islower():
        return False
    if t.rstrip().endswith((",", ";", "、", "，")):  # 半句
        return False
    # 只有一个单词且以右括号收尾，多半是标题换行后的残片
    if re.fullmatch(r"[\w\-\.]+\)", t):
        return False
    words = re.findall(r"[A-Za-z]{2,}", t)
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", t))
    return has_cjk or len(words) >= 2 or (len(words) == 1 and len(t) <= 28)


def lines_to_blocks(lines: Iterable[tuple[str, float, bool]], page: int = 0,
                    body_size: float = 10.0) -> list[Block]:
    """lines: (text, font_size, bold)"""
    blocks: list[Block] = []
    buf: list[str] = []
    buf_kind = "para"

    def flush():
        nonlocal buf, buf_kind
        if not buf:
            return
        text = "\n".join(buf).strip()
        if text:
            blocks.append(Block(buf_kind, text, page))
        buf = []
        buf_kind = "para"

    for text, size, bold in lines:
        t = text.strip()
        if not t:
            flush()
            continue
        if is_page_number(t) or is_junk_line(t):
            continue
        if is_command_line(t):
            if buf_kind != "command":
                flush()
                buf_kind = "command"
            buf.append(t)
            continue
        if buf_kind == "command":
            # 命令块内的输出/续行
            if is_command_continuation(text) or re.match(r"^\s{2,}\S", text):
                buf.append(text.rstrip())
                continue
            # PDF 表格里命令被折行：如 "Device(config-if)# switchport trunk" +
            # "native vlan 200"，续行顶格、小写开头、很短、无句末标点
            if buf and _looks_like_wrapped_command(t):
                buf[-1] = f"{buf[-1]} {t}"
                continue
            flush()
        # 标题判定：字号明显大于正文，或粗体且较短；并排除残句
        is_head = (size >= body_size * 1.12 and len(t) <= 90) or \
                  (bold and size >= body_size * 1.02 and len(t) <= 60)
        if is_head and not _looks_like_heading(t):
            is_head = False
        if is_head:
            flush()
            level = 1 if size >= body_size * 1.45 else (2 if size >= body_size * 1.25 else 3)
            blocks.append(Block("heading", t, page, level))
            continue
        buf.append(t)
    flush()
    return blocks


# --------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------
def _page_lines(page: "fitz.Page") -> list[tuple[str, float, bool]]:
    out: list[tuple[str, float, bool]] = []
    d = page.get_text("dict")
    for b in d.get("blocks", []):
        for line in b.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue
            text = "".join(s.get("text", "") for s in spans)
            if not text.strip():
                continue
            size = max(s.get("size", 0) for s in spans)
            bold = any("bold" in s.get("font", "").lower() or (s.get("flags", 0) & 16)
                       for s in spans)
            out.append((text, size, bold))
    return out


def _detect_noise_lines(pages: list[list[tuple[str, float, bool]]], scan: int,
                        ratio: float) -> set[str]:
    """跨页重复出现在页首/页尾的行 = 页眉页脚。"""
    counter: Counter[str] = Counter()
    total = max(len(pages), 1)
    for lines in pages:
        top = {l[0].strip() for l in lines[:scan] if l[0].strip()}
        bottom = {l[0].strip() for l in lines[-scan:] if l[0].strip()}
        for s in top | bottom:
            counter[s] += 1
    return {s for s, c in counter.items() if c / total >= ratio and len(s) <= 120}


def _is_toc_page(lines: list[tuple[str, float, bool]], dot_ratio: float) -> bool:
    texts = [l[0] for l in lines if l[0].strip()]
    if len(texts) < 8:
        return False
    return sum(1 for t in texts if is_toc_line(t)) / len(texts) >= dot_ratio


def parse_pdf(path: Path, cfg: dict) -> Document:
    pcfg = cfg.get("parse", {})
    scan = int(pcfg.get("header_footer_scan_lines", 3))
    ratio = float(pcfg.get("header_footer_repeat_ratio", 0.6))
    dot_ratio = float(pcfg.get("toc_page_dot_ratio", 0.25))
    min_chars = int(pcfg.get("min_page_chars", 40))

    doc = fitz.open(str(path))
    raw_pages = [_page_lines(p) for p in doc]
    noise = _detect_noise_lines(raw_pages, scan, ratio)

    # 正文主字号：按字符数加权
    size_counter: Counter[float] = Counter()
    for lines in raw_pages:
        for text, size, _ in lines:
            size_counter[round(size, 1)] += len(text)
    body_size = size_counter.most_common(1)[0][0] if size_counter else 10.0

    blocks: list[Block] = []
    for i, lines in enumerate(raw_pages, start=1):
        lines = [l for l in lines if l[0].strip() not in noise]
        if _is_toc_page(lines, dot_ratio):
            continue
        if sum(len(l[0]) for l in lines) < min_chars:
            continue
        # 版权/免责声明页：整页跳过
        junk_hits = sum(1 for l in lines if is_junk_line(l[0]))
        if junk_hits >= 2:
            continue
        blocks.extend(lines_to_blocks(lines, page=i, body_size=body_size))

    meta = {
        "pages": doc.page_count,
        "title": (doc.metadata or {}).get("title", ""),
        "body_font_size": body_size,
    }
    doc.close()
    return Document(path=path, blocks=blocks, meta=meta)


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------
class _HTMLBlocks(HTMLParser):
    DROP = {"script", "style", "nav", "footer", "header", "aside", "noscript", "form"}
    HEAD = {"h1": 1, "h2": 2, "h3": 3, "h4": 3, "h5": 4, "h6": 4}

    def __init__(self, drop_tags: set[str]):
        super().__init__(convert_charrefs=True)
        self.drop = drop_tags
        self.skip_depth = 0
        self.blocks: list[Block] = []
        self.buf: list[str] = []
        self.kind = "para"
        self.level = 0

    def _flush(self):
        text = normalize_text(" ".join(self.buf)).strip()
        if text:
            self.blocks.append(Block(self.kind, text, 0, self.level))
        self.buf = []
        self.kind = "para"
        self.level = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.drop:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag in self.HEAD:
            self._flush()
            self.kind, self.level = "heading", self.HEAD[tag]
        elif tag == "pre":
            self._flush()
            self.kind = "code"
        elif tag in ("p", "li", "tr", "div", "br"):
            self._flush()

    def handle_endtag(self, tag):
        if tag in self.drop:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth:
            return
        if tag in self.HEAD or tag in ("pre", "p", "li", "tr"):
            self._flush()

    def handle_data(self, data):
        if self.skip_depth:
            return
        if data.strip():
            self.buf.append(data)


_P_TAG = re.compile(r"<p\b([^>]*)>(.*?)</p>", re.S | re.I)
_CLASS_ATTR = re.compile(r'class\s*=\s*"?([A-Za-z0-9_\- ]+)"?', re.I)
_HEAD_RE = re.compile(r"^\s*(?:\d+(?:\.\d+)*\s+\S|第[一二三四五六七八九十\d]+[章节]|附[A-Z]?\s)")


def _strip_tags(s: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return (s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
             .replace("&nbsp;", " ").replace("&quot;", '"')
             .replace("\u00a0", " ").replace("\u3000", " "))


def _parse_word_html(raw: str, path: Path) -> Document:
    """H3C 手册是 Word 导出的 HTML：命令行在 class=TerminalDisplay 的 <p> 里。"""
    blocks: list[Block] = []
    cmd_buf: list[str] = []

    def flush_cmd():
        nonlocal cmd_buf
        if cmd_buf:
            blocks.append(Block("command", "\n".join(cmd_buf)))
            cmd_buf = []

    for m in _P_TAG.finditer(raw):
        attrs, inner = m.group(1), m.group(2)
        cls_m = _CLASS_ATTR.search(attrs)
        cls = cls_m.group(1) if cls_m else ""
        text = _strip_tags(inner).strip()
        if not text:
            continue
        if "TerminalDisplay" in cls:
            cmd_buf.append(text)
            continue
        flush_cmd()
        if len(text) <= 80 and _HEAD_RE.match(text):
            blocks.append(Block("heading", text, level=2))
        else:
            blocks.append(Block("para", text))
    flush_cmd()
    return Document(path=path, blocks=blocks, meta={"format": "html-word"})


def parse_html(path: Path, cfg: dict) -> Document:
    drop = set(cfg.get("parse", {}).get("html_drop_tags",
                                        ["nav", "footer", "header", "script", "style"]))
    raw = path.read_text(encoding="utf-8", errors="ignore")
    if "TerminalDisplay" in raw:  # 厂商手册的 Word-HTML 版式
        return _parse_word_html(raw, path)
    p = _HTMLBlocks(drop)
    p.feed(raw)
    p._flush()
    # <pre> 内容若含命令行，转为 command
    blocks = []
    for b in p.blocks:
        if b.type == "code" and any(is_command_line(l) for l in b.text.splitlines()[:3]):
            b.type = "command"
        blocks.append(b)
    return Document(path=path, blocks=blocks, meta={"format": "html"})


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------
_FENCE = re.compile(r"^\s*(```|~~~)")


def parse_markdown(path: Path, cfg: dict) -> Document:
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    blocks: list[Block] = []
    buf: list[str] = []
    i = 0

    def flush_para():
        nonlocal buf
        text = "\n".join(buf).strip()
        if text:
            blocks.append(Block("para", normalize_text(text)))
        buf = []

    while i < len(lines):
        line = lines[i]
        if _FENCE.match(line):
            flush_para()
            fence = _FENCE.match(line).group(1)
            body: list[str] = []
            i += 1
            while i < len(lines) and fence not in lines[i]:
                body.append(lines[i])
                i += 1
            text = "\n".join(body).strip()
            if text:
                kind = "command" if any(is_command_line(l) for l in body[:3]) else "code"
                blocks.append(Block(kind, text))
            i += 1
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", line)
        if m:
            flush_para()
            blocks.append(Block("heading", normalize_text(m.group(2)).strip(),
                                level=len(m.group(1))))
            i += 1
            continue
        if not line.strip():
            flush_para()
            i += 1
            continue
        if is_command_line(line):
            # 连续命令行合并为一个命令块
            body = []
            while i < len(lines) and (is_command_line(lines[i]) or is_command_continuation(lines[i])):
                body.append(lines[i].rstrip())
                i += 1
                if i < len(lines) and not lines[i].strip():
                    break
            flush_para()
            blocks.append(Block("command", "\n".join(body)))
            continue
        buf.append(line)
        i += 1
    flush_para()
    return Document(path=path, blocks=blocks, meta={"format": "markdown"})


# --------------------------------------------------------------------------
# 纯文本
# --------------------------------------------------------------------------
def parse_text(path: Path, cfg: dict) -> Document:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    lines = [(l, 10.0, False) for l in clean_lines(raw.splitlines())]
    blocks: list[Block] = []
    buf: list[str] = []
    for line, size, bold in lines:
        if not line.strip():
            if buf:
                blocks.append(Block("para", "\n".join(buf)))
                buf = []
            continue
        if is_command_line(line):
            if buf:
                blocks.append(Block("para", "\n".join(buf)))
                buf = []
            blocks.append(Block("command", line))
            continue
        # Markdown 风格标题（语料里的 .txt 多为 markdown 导出）
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            if buf:
                blocks.append(Block("para", "\n".join(buf)))
                buf = []
            blocks.append(Block("heading", m.group(2).strip(), level=len(m.group(1))))
            continue
        # 常见的章节标题形式：第X章 / 1.2.3 / 一、
        if re.match(r"^(第[一二三四五六七八九十百\d]+[章节]|\d+\.\d+(\.\d+)?\s|^[一二三四五六七八九十]+、)", line.strip()):
            if buf:
                blocks.append(Block("para", "\n".join(buf)))
                buf = []
            blocks.append(Block("heading", line.strip(), level=2))
            continue
        buf.append(line)
    if buf:
        blocks.append(Block("para", "\n".join(buf)))
    return Document(path=path, blocks=blocks, meta={"format": "text"})


# --------------------------------------------------------------------------
def parse_file(path: Path, cfg: dict) -> Document:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return parse_pdf(path, cfg)
    if suffix in (".html", ".htm"):
        return parse_html(path, cfg)
    if suffix in (".md", ".markdown"):
        return parse_markdown(path, cfg)
    if suffix in (".txt", ".text"):
        return parse_text(path, cfg)
    raise ValueError(f"不支持的格式: {path}")
