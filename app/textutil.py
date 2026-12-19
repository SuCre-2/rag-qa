"""文本清洗、命令块识别、中英混合分词。

分词规则对应开题报告 2.2-3）的要求：
  * 中文部分分词后参与匹配；
  * 英文命令与术语按词项 + 短语 n-gram 保留（show ip route 既保留整条短语，
    也保留 show / ip / route 三个词项），避免整条命令只能精确匹配。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable

import jieba

# --------------------------------------------------------------------------
# 命令块识别
# --------------------------------------------------------------------------
# Cisco:  Router(config-if)# / Switch# / Device> / R1(config)#
# 华为:   [Huawei] / [Huawei-GigabitEthernet0/0/1] / <Huawei>
# H3C:    [H3C] / [H3C-Vlan-interface10] / <H3C>
_CMD_PATTERNS = [
    re.compile(r"^\s*[A-Za-z][\w\-\.]{0,30}\((?:config|cfg)[\w\-]*\)[#>]\s?\S.*$"),
    re.compile(r"^\s*(?:Router|Switch|Device|R\d{1,2}|SW\d{1,2}|S\d{1,2}|CE\d?|AR\d+)[\w\-\.]*[#>]\s?\S.*$"),
    re.compile(r"^\s*\[\s*(?:Huawei|H3C|hw|SW|R)[\w\-\./]*\s*\]\s*\S.*$", re.I),
    re.compile(r"^\s*<\s*(?:Huawei|H3C)[\w\-\.]*\s*>\s*\S.*$", re.I),
]
# 纯提示符行（无命令），也视为命令块的一部分（表示进入某视图）
# 注意：方括号只认 华为/H3C 的提示符，否则会把 "[x]" 这类选项标记误判为命令
_PROMPT_ONLY = re.compile(
    r"^\s*(?:[A-Za-z][\w\-\.]{0,30}(?:\([\w\-]*\))?[#>]"
    r"|\[\s*(?:Huawei|H3C|hw)[\w\-\./]*\s*\]"
    r"|<\s*(?:Huawei|H3C)\s*>)\s*$", re.I)

# 版权页 / 页脚等固定噪声
_JUNK_PATTERNS = [
    re.compile(r"Americas Headquarters", re.I),
    re.compile(r"^\s*Cisco Systems, Inc\.?"),
    re.compile(r"^\s*\d+\s+West Tasman Drive", re.I),
    re.compile(r"San Jose, CA\s*95134", re.I),
    re.compile(r"^\s*(Tel|Fax):\s*[\d\s\-+]+"),
    re.compile(r"First Published:|Last Modified:|Release:\s*[\d\.x]", re.I),
    re.compile(r"All rights reserved", re.I),
    re.compile(r"^\s*http[s]?://\S+\s*$"),
    re.compile(r"^\s*(ISBN|Printed in|CCDE|Cisco Press)", re.I),
    re.compile(r"^\s*\[x\]\s*$", re.I),
    re.compile(r"SUBJECT TO CHANGE WITHOUT NOTICE", re.I),
    re.compile(r"INFORMATION PACKET THAT SHIPPED", re.I),
    re.compile(r"trademarks of Cisco", re.I),
    re.compile(r"^\s*THE SPECIFICATIONS AND INFORMATION", re.I),
    re.compile(r"^\s*ANY WARRANTY", re.I),
]

# 命令块里常见的续行：缩进、注释、空行、输出行
_CMD_CONT_RE = re.compile(r"^(\s{2,}|\s*!|\s*#|\s*%|\s*\||\s*\d+\.\d+\.\d+\.\d+\s|\s*[A-Z]\s+[\d\./]+\s)")


def is_command_line(line: str) -> bool:
    if not line.strip():
        return False
    if _PROMPT_ONLY.match(line):
        return True
    return any(p.match(line) for p in _CMD_PATTERNS)


def is_command_continuation(line: str) -> bool:
    return bool(_CMD_CONT_RE.match(line))


# --------------------------------------------------------------------------
# 清洗
# --------------------------------------------------------------------------
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff"), None)
_PAGE_NUM_RE = re.compile(r"^\s*(?:[-—–]\s*)?\d{1,4}\s*(?:[-—–])?\s*$")
_TOC_RE = re.compile(r"\.{4,}\s*\d+\s*$")


def normalize_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.translate(_ZERO_WIDTH)
    s = s.replace("\u00a0", " ").replace("\u3000", " ")
    # 中文之间被 PDF 塞入的多余空格
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    return s


def is_page_number(line: str) -> bool:
    return bool(_PAGE_NUM_RE.match(line))


def is_toc_line(line: str) -> bool:
    return bool(_TOC_RE.search(line))


def is_junk_line(line: str) -> bool:
    return any(p.search(line) for p in _JUNK_PATTERNS)


def clean_lines(lines: Iterable[str]) -> list[str]:
    out: list[str] = []
    for ln in lines:
        ln = normalize_text(ln).rstrip()
        if not ln.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(ln)
    while out and out[0] == "":
        out.pop(0)
    while out and out[-1] == "":
        out.pop()
    return out


# --------------------------------------------------------------------------
# 分词
# --------------------------------------------------------------------------
_EN_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "is",
    "are", "be", "as", "at", "by", "from", "that", "this", "it", "its", "if",
    "you", "we", "can", "will", "not", "no", "but", "so", "than", "then", "when",
}
_ZH_STOP = {
    "的", "了", "和", "与", "及", "或", "在", "是", "有", "对", "中", "上", "下",
    "可以", "一个", "这个", "那个", "我们", "你们", "他们", "如果", "因为", "所以",
    "以及", "进行", "通过", "使用", "需要", "如何", "什么", "怎么", "为什么",
}

_ASCII_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_\-\./:]*")
_CJK = re.compile(r"[\u4e00-\u9fff]+")
_SPLIT_PUNCT = re.compile(r"[\s，。；：！？、（）【】《》“”‘’·,;:!?()\[\]{}<>\"'`~|\\]+")


def _split_cjk(text: str) -> list[str]:
    toks: list[str] = []
    for seg in _CJK.findall(text):
        for w in jieba.lcut(seg, HMM=True):
            w = w.strip()
            if len(w) >= 2 and w not in _ZH_STOP:
                toks.append(w)
            elif len(w) == 1 and w not in _ZH_STOP and _CJK.match(w):
                toks.append(w)
    return toks


def tokenize(text: str, keep_phrases: bool = True, phrase_max_words: int = 4,
             lowercase: bool = True) -> list[str]:
    """中英混合分词：中文 jieba，英文词项 + 短语 n-gram。"""
    if not text:
        return []
    text = normalize_text(text)
    tokens: list[str] = []

    # 1) 英文/数字词项，按出现顺序记录，用于生成短语
    ascii_words = _ASCII_WORD.findall(text)
    if lowercase:
        ascii_words = [w.lower().rstrip(".") for w in ascii_words]
    for w in ascii_words:
        if len(w) >= 2 and w not in _EN_STOP:
            tokens.append(w)

    # 2) 英文短语 n-gram：只在连续出现的英文词之间生成
    if keep_phrases:
        runs = _split_ascii_runs(text)
        for run in runs:
            ws = [w.lower().rstrip(".") for w in run]
            ws = [w for w in ws if w]
            for n in range(2, min(phrase_max_words, len(ws)) + 1):
                for i in range(len(ws) - n + 1):
                    phrase = " ".join(ws[i:i + n])
                    if phrase not in _EN_STOP:
                        tokens.append(phrase)

    # 3) 中文分词
    tokens.extend(_split_cjk(text))
    return tokens


def _split_ascii_runs(text: str) -> list[list[str]]:
    """把文本切成「连续英文词」的若干段，遇到中文或标点即断开。"""
    runs: list[list[str]] = []
    cur: list[str] = []
    for m in re.finditer(r"[\u4e00-\u9fff]|" + _ASCII_WORD.pattern, text):
        tok = m.group(0)
        if _CJK.match(tok):
            if cur:
                runs.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        runs.append(cur)
    return runs


# --------------------------------------------------------------------------
# 其它小工具
# --------------------------------------------------------------------------
def guess_vendor(text: str, filename: str = "") -> str:
    """按文件名 / 内容关键词判定厂商。"""
    probe = (filename + " " + text[:4000]).lower()
    if "h3c" in probe or "[h3c" in probe:
        return "h3c"
    if "huawei" in probe or "华为" in probe or "[huawei" in probe or "netengine" in probe:
        return "huawei"
    if "cisco" in probe or "思科" in probe or "ios xe" in probe or "catalyst" in probe:
        return "cisco"
    return "general"


def guess_doc_type(filename: str, text: str = "") -> str:
    n = filename.lower()
    if any(k in n for k in ("配置指南", "configuration guide", "command reference")):
        return "手册"
    if any(k in n for k in ("rfc",)):
        return "标准"
    if any(k in n for k in ("教材", "textbook", "computer networks")):
        return "教材"
    if any(k in n for k in ("实验", "lab")):
        return "实验"
    if n.endswith((".md", ".markdown")):
        return "笔记"
    return "指南"


def sha1_short(s: str, n: int = 12) -> str:
    import hashlib
    return hashlib.sha1(s.encode("utf-8", "ignore")).hexdigest()[:n]
