"""全语料图片抽取 + 多模态视觉理解（OCR + 拓扑/图表理解）。

设计目标：
- 抽取 PDF 内嵌图片 / 低文本页整页渲染 / 矢量拓扑页渲染，以及 HTML 内容图片；
- 用多模态模型读取图中文字并理解图意（拓扑节点、接口、链路、标注等）；
- 结果按图片内容 sha1 缓存；生成 kind="image" 的文本片段供 BM25/向量检索；
- 离线入库，不影响在线问答链路；不修改原始文件。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote

import requests
from PIL import Image

from .chunker import Chunk
from .config import Config
from .textutil import sha1_short

logger = logging.getLogger("vision")


@dataclass
class FigureItem:
    kind: str                 # pdf_image / pdf_page / html_image / md_image
    path: Path
    page: int = 0
    index: int = 0
    data: bytes | None = None
    url: str = ""
    context: str = ""
    sha1: str = ""


_DEFAULT_PROMPT = (
    "你是网络技术资料的多模态图像理解助手。请真正理解图片内容而不是只做逐字 OCR。"
    "只用 JSON 返回：type(topology/diagram/screenshot/table/chart/photo/logo/icon/decor/other),"
    " title, summary, topology{devices,links,labels,description}, ocr_text, commands, key_points。"
    "拓扑图必须识别节点、接口、连线、IP/VLAN 标注；看不清写模糊，不要编造。非拓扑图 topology 为 {}。"
)

_BAD_HTML_IMG = re.compile(
    r"(logo|hot|banner|导航|arrow\.gif|icon|qr_|wechat|weibo|douyin|toutiao|menu-|"
    r"shangye|zs1|_ZS|_KX|TJW|video|fileIcon|NewWebUI|tres/images|"
    r"weixin|social|qrcode)", re.I)
_BAD_HTML_ALT = re.compile(r"^(警告|注意|提示|说明|窍门)$")


def vcfg(cfg: Config) -> dict:
    return cfg.get("vision", {}) or {}


def _root(cfg: Config) -> Path:
    return Path(cfg.get("_root", "."))


def _cache_dir(cfg: Config) -> Path:
    p = _root(cfg) / vcfg(cfg).get("cache_dir", "data/vision_cache")
    p.mkdir(parents=True, exist_ok=True)
    return p


def _image_dir(cfg: Config) -> Path:
    p = _root(cfg) / vcfg(cfg).get("image_dir", "data/figures")
    p.mkdir(parents=True, exist_ok=True)
    return p


def _ocr_cache_dir(cfg: Config) -> Path:
    p = _root(cfg) / vcfg(cfg).get("ocr_cache_dir", "data/ocr_cache")
    p.mkdir(parents=True, exist_ok=True)
    return p


def _local_ocr(sha: str, img_path: Path, cfg: Config) -> str:
    """本地 OCR（Windows 内置 OCR），按图片内容 sha1 缓存。"""
    cache = _ocr_cache_dir(cfg) / f"{sha}.txt"
    if cache.exists():
        try:
            return cache.read_text(encoding="utf-8")
        except Exception:
            pass
    try:
        from .winocr import ocr_image
        text = ocr_image(img_path)
    except Exception as e:
        logger.debug("本地 OCR 不可用：%s", e)
        text = ""
    try:
        cache.write_text(text, encoding="utf-8")
    except Exception:
        pass
    return text


def _prompt(cfg: Config, short: bool = False) -> str:
    key = "short_prompt_file" if short else "prompt_file"
    default = "app/prompts/system_vision_short.txt" if short else "app/prompts/system_vision.txt"
    p = _root(cfg) / vcfg(cfg).get(key, default)
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return _DEFAULT_PROMPT


def _is_topology_context(item: FigureItem) -> bool:
    s = f"{item.context} {item.path.name} {str(item.path.parent)}"
    return bool(re.search(r"拓扑|topology|组网|课程实验|拓扑场景", s, re.I))


def _sha1_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def _normalize_jpeg(data: bytes, cfg: Config, max_side: int | None = None) -> tuple[bytes, tuple[int, int]] | None:
    vc = vcfg(cfg)
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        # 透明 PNG 默认转 RGB 会变黑底（连线/深色文字不可见），先合成到白底
        if im.mode in ("RGBA", "LA") or "transparency" in im.info:
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        side = int(max_side or vc.get("max_side", 1100))
        if max(im.size) > side:
            im.thumbnail((side, side))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=int(vc.get("jpeg_quality", 82)), optimize=True)
        return buf.getvalue(), im.size
    except Exception:
        return None


def _dims_ok(im: Image.Image, cfg: Config, html: bool = False) -> bool:
    vc = vcfg(cfg)
    w, h = im.size
    if html:
        min_w = int(vc.get("html_min_width", 160))
        min_h = int(vc.get("html_min_height", 100))
        min_area = int(vc.get("html_min_area", 24000))
    else:
        min_w = int(vc.get("min_width", 160))
        min_h = int(vc.get("min_height", 120))
        min_area = int(vc.get("min_area", 40000))
    if w < min_w or h < min_h or w * h < min_area:
        return False
    max_aspect = float(vc.get("max_aspect", 8.0))
    if max(w, h) / max(1, min(w, h)) > max_aspect:
        return False
    return True


def _pdf_context(page) -> str:
    try:
        text = page.get_text("text") or ""
    except Exception:
        return ""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    head = " ".join(lines[:3])[:160]
    caps = [l for l in lines if re.match(r"^(图|表|Figure|Table)\s*[0-9A-Za-z一二三四五六七八九十]", l, re.I)][:2]
    out = f"页面开头：{head}" if head else ""
    if caps:
        out += f"；图注候选：{' / '.join(caps)[:200]}"
    return out


def extract_pdf_figures(path: Path, cfg: Config) -> list[FigureItem]:
    """抽取 PDF 内的有效图片；低文本图片页/矢量拓扑页渲染整页。"""
    import fitz
    vc = vcfg(cfg)
    min_w = int(vc.get("min_width", 160))
    min_h = int(vc.get("min_height", 120))
    min_area = int(vc.get("min_area", 40000))
    max_aspect = float(vc.get("max_aspect", 8.0))
    items: list[FigureItem] = []
    seen_hash: set[str] = set()
    seen_xref: set[int] = set()
    try:
        doc = fitz.open(str(path))
    except Exception:
        return items
    try:
        for pno, page in enumerate(doc, start=1):
            try:
                text = page.get_text("text") or ""
                infos = page.get_images(full=True)
                ctx = _pdf_context(page)
                # 低文本图片页：整页渲染一次，避免只抽到图块丢失版式信息
                if len(text.strip()) < 80 and infos:
                    try:
                        pix = page.get_pixmap(dpi=140)
                        data = pix.tobytes("png")
                        hsh = _sha1_bytes(data)
                        if hsh not in seen_hash:
                            seen_hash.add(hsh)
                            items.append(FigureItem("pdf_page", path, pno, len(items) + 1,
                                                    data=data, context=ctx, sha1=hsh))
                    except Exception:
                        pass
                    continue
                page_has = False
                for info in infos:
                    xref = int(info[0])
                    if xref in seen_xref:
                        continue
                    seen_xref.add(xref)
                    try:
                        w0, h0 = int(info[2]), int(info[3])
                        if w0 < min_w or h0 < min_h or w0 * h0 < min_area:
                            continue
                        pix = fitz.Pixmap(doc, xref)
                        if pix.n - pix.alpha >= 4:
                            pix = fitz.Pixmap(fitz.csRGB, pix)
                        w, h = pix.width, pix.height
                        if w < min_w or h < min_h or w * h < min_area:
                            continue
                        if max(w, h) / max(1, min(w, h)) > max_aspect:
                            continue
                        data = pix.tobytes("png")
                        hsh = _sha1_bytes(data)
                        if hsh in seen_hash:
                            continue
                        seen_hash.add(hsh)
                        page_has = True
                        items.append(FigureItem("pdf_image", path, pno, len(items) + 1,
                                                data=data, context=ctx, sha1=hsh))
                    except Exception as e:
                        logger.debug("PDF 图片提取失败 %s p%s: %s", path.name, pno, e)
                # 只有矢量绘图、没有有效位图的拓扑页：渲染整页
                if not page_has and ("拓扑" in text or "topology" in text.lower()):
                    try:
                        if len(page.get_drawings()) >= 20 and len(text.strip()) <= 2500:
                            pix = page.get_pixmap(dpi=140)
                            data = pix.tobytes("png")
                            hsh = _sha1_bytes(data)
                            if hsh not in seen_hash:
                                seen_hash.add(hsh)
                                items.append(FigureItem("pdf_page", path, pno, len(items) + 1,
                                                        data=data, context=ctx, sha1=hsh))
                    except Exception:
                        pass
            except Exception as e:
                logger.debug("PDF 页面处理失败 %s p%s: %s", path.name, pno, e)
    finally:
        doc.close()
    return items


class _ImgParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.imgs: list[dict] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "img":
            self.imgs.append({k.lower(): (v or "") for k, v in attrs})


def _resolve_html_src(src: str, html_path: Path) -> tuple[str | None, bool]:
    """返回 (url_or_local_path, is_url)。"""
    src = (src or "").strip()
    if not src or src.startswith("data:"):
        return None, False
    if src.startswith("//"):
        return "https:" + src, True
    if src.lower().startswith(("http://", "https://")):
        return src, True
    local = (html_path.parent / unquote(src.split("?")[0].split("#")[0])).resolve()
    if local.exists():
        return str(local), False
    return None, False


def extract_html_figures(path: Path, cfg: Config) -> list[FigureItem]:
    if not vcfg(cfg).get("process_html", True):
        return []
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []
    parser = _ImgParser()
    try:
        parser.feed(raw)
    except Exception:
        pass
    items: list[FigureItem] = []
    seen_src: set[str] = set()
    for a in parser.imgs:
        src = a.get("src", "")
        alt = (a.get("alt", "") or "").strip()
        if not src or src in seen_src:
            continue
        seen_src.add(src)
        if _BAD_HTML_IMG.search(src) or _BAD_HTML_ALT.match(alt):
            continue
        if re.search(r"\.svg(\?|$)", src, re.I):
            continue  # SVG 图标/公式暂不进入视觉模型
        target, is_url = _resolve_html_src(src, path)
        if not target:
            continue
        ctx = f"alt：{alt}" if alt else ""
        try:
            from html import unescape
            pos = raw.find(src)
            if pos < 0:
                pos = raw.find(unquote(src))
            if pos >= 0:
                near = raw[max(0, pos - 280): pos + len(src) + 280]
                near = unescape(re.sub(r"<[^>]+>", " ", near))
                near = re.sub(r"\s+", " ", near).strip()
                if near:
                    ctx = (ctx + "；" if ctx else "") + f"邻近文字：{near[:220]}"
        except Exception:
            pass
        data = None
        if not is_url:
            try:
                data = Path(target).read_bytes()
            except Exception:
                continue
        items.append(FigureItem("html_image", path, 0, len(items) + 1, data=data,
                                url=target if is_url else "", context=ctx,
                                sha1=_sha1_bytes(data) if data else ""))
    return items


def extract_markdown_figures(path: Path, cfg: Config) -> list[FigureItem]:
    if not vcfg(cfg).get("process_html", True):
        return []
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []
    items: list[FigureItem] = []
    seen: set[str] = set()
    for m in re.finditer(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", raw):
        alt, src = m.group(1).strip(), m.group(2).strip()
        if src in seen or re.search(r"\.svg(\?|$)", src, re.I):
            continue
        seen.add(src)
        target, is_url = _resolve_html_src(src, path)
        if not target:
            continue
        data = None
        if not is_url:
            try:
                data = Path(target).read_bytes()
            except Exception:
                continue
        items.append(FigureItem("md_image", path, 0, len(items) + 1, data=data,
                                url=target if is_url else "", context=f"alt：{alt}" if alt else "",
                                sha1=_sha1_bytes(data) if data else ""))
    return items


def extract_figures(path: Path, cfg: Config) -> list[FigureItem]:
    suf = path.suffix.lower()
    if suf == ".pdf":
        return extract_pdf_figures(path, cfg)
    if suf in (".html", ".htm"):
        return extract_html_figures(path, cfg)
    if suf in (".md", ".markdown"):
        return extract_markdown_figures(path, cfg)
    return []


def _download(url: str, cfg: Config) -> bytes | None:
    vc = vcfg(cfg)
    cache = _cache_dir(cfg) / f"url_{_sha1_bytes(url.encode('utf-8'))}.bin"
    if cache.exists():
        try:
            return cache.read_bytes()
        except Exception:
            pass
    timeout = float(vc.get("html_timeout_s", 15))
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    for attempt in range(2):
        try:
            r = requests.get(url, headers=headers, timeout=timeout)
            if r.status_code == 200 and r.content:
                try:
                    cache.write_bytes(r.content)
                except Exception:
                    pass
                return r.content
        except Exception:
            if attempt == 0:
                time.sleep(0.8)
    return None


def _parse_json(text: str) -> dict:
    if not text:
        return {}
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    a, b = s.find("{"), s.rfind("}")
    if a >= 0 and b > a:
        try:
            obj = json.loads(s[a:b + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {"_parse_failed": True, "type": "other", "summary": s[:600],
            "topology": {}, "ocr_text": "", "commands": [], "key_points": []}


def _as_list(x) -> list[str]:
    if not x:
        return []
    if isinstance(x, (list, tuple)):
        return [str(v).strip() for v in x if str(v).strip()]
    if isinstance(x, dict):
        out = []
        for k, v in x.items():
            if isinstance(v, (list, tuple)):
                v = "、".join(str(i) for i in v)
            out.append(f"{k}: {v}")
        return out
    return [str(x).strip()] if str(x).strip() else []


def _format_result(result: dict, file: str, page: int, context: str = "") -> str:
    lines: list[str] = []
    typ = str(result.get("type") or "other").strip().lower()
    title = str(result.get("title") or "").strip()
    summary = str(result.get("summary") or "").strip()
    if title:
        lines.append(f"标题：{title[:160]}")
    if summary:
        lines.append(f"图意：{summary[:500]}")
    topo = result.get("topology") or {}
    if isinstance(topo, dict):
        devs = _as_list(topo.get("devices"))
        links = _as_list(topo.get("links"))
        labels = _as_list(topo.get("labels"))
        desc = str(topo.get("description") or "").strip()
        if devs:
            lines.append("拓扑设备：" + "；".join(devs)[:300])
        if links:
            lines.append("拓扑连接：" + "；".join(links)[:500])
        if labels:
            lines.append("拓扑标注：" + "；".join(labels)[:300])
        if desc:
            lines.append("拓扑说明：" + desc[:400])
    ocr = result.get("ocr_text")
    if ocr:
        if isinstance(ocr, list):
            ocr = "；".join(_as_list(ocr))
        ocr = str(ocr).strip()
        if ocr:
            lines.append("图中文字：" + ocr[:500])
    cmds = _as_list(result.get("commands"))
    if cmds:
        lines.append("图中命令：" + "；".join(cmds)[:400])
    kps = _as_list(result.get("key_points"))
    if kps:
        lines.append("关键要点：" + "；".join(kps)[:400])
    if context:
        lines.append(f"页面线索：{context[:200]}")
    return "\n".join(lines).strip()


def _useless(result: dict, cfg: Config) -> bool:
    typ = str(result.get("type") or "other").strip().lower()
    skip = {str(x).lower() for x in (vcfg(cfg).get("skip_types") or [])}
    if typ in skip:
        return True
    topo = result.get("topology") or {}
    has_topo = isinstance(topo, dict) and bool(
        topo.get("devices") or topo.get("links") or topo.get("description"))
    ocr = str(result.get("ocr_text") or "").strip()
    cmds = _as_list(result.get("commands"))
    if typ in ("photo", "other", "decor", "logo", "icon") and not has_topo and not ocr and not cmds:
        return True
    return False


def analyze_figure(item: FigureItem, cfg: Config, force: bool = False) -> dict:
    """分析单张图片，返回 {sha1, image_file, result, usage, error?}。"""
    vc = vcfg(cfg)
    data = item.data
    if data is None and item.url:
        data = _download(item.url, cfg)
    if not data:
        return {"error": "图片为空或下载失败", "url": item.url}
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        if not _dims_ok(im, cfg, html=item.kind in ("html_image", "md_image")):
            return {"skipped": "尺寸过小或比例异常"}
        topo = _is_topology_context(item)
        side = int(vc.get("max_side", 1100)) if topo else int(vc.get("short_max_side", 720))
        norm = _normalize_jpeg(data, cfg, side)
        if not norm:
            return {"error": "图片无法解码"}
        jpeg, size = norm
    except Exception as e:
        return {"error": f"图片解析失败：{e}"}
    sha = _sha1_bytes(jpeg)
    img_path = _image_dir(cfg) / f"{sha}.jpg"
    if not img_path.exists():
        try:
            img_path.write_bytes(jpeg)
        except Exception:
            pass
    ocr_text = _local_ocr(sha, img_path, cfg)
    cache_path = _cache_dir(cfg) / f"{sha}.json"
    if cache_path.exists() and not force:
        try:
            c = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(c, dict) and c.get("result"):
                return {"sha1": sha, "image_file": f"data/figures/{sha}.jpg",
                        "result": c["result"], "ocr_text": ocr_text,
                        "usage": c.get("usage", {}), "cached": True,
                        "size": list(size)}
        except Exception:
            pass
    # 全部语料图片都做本地 OCR；只有拓扑/图示上下文才调用多模态视觉模型理解结构
    if not topo:
        return {"sha1": sha, "image_file": f"data/figures/{sha}.jpg",
                "result": {"type": "ocr", "summary": "图片文字 OCR", "topology": {},
                           "ocr_text": "", "commands": [], "key_points": []},
                "ocr_text": ocr_text, "ocr_only": True, "cached": False, "size": list(size)}

    base_url = (vc.get("base_url") or cfg.get_path("generation.base_url", "https://api.deepseek.com")).rstrip("/")
    key = os.environ.get("DEEPSEEK_API_KEY") or cfg.get_path("generation.api_key", "")
    model = vc.get("model") or cfg.get_path("generation.model", "deepseek-chat")
    if not key:
        return {"error": "未配置 DEEPSEEK_API_KEY"}
    prompt = _prompt(cfg, short=not topo)
    ctx = (item.context or "").strip()
    user_text = f"文件：{item.path.name}\n页码：{item.page or '?'}\n"
    if ctx:
        user_text += f"上下文：{ctx[:400]}\n"
    user_text += "请严格按系统提示分析这张图片，只输出 JSON。"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
            ]},
        ],
        "temperature": float(vc.get("temperature", 0.0)),
        "max_tokens": int(vc.get("max_tokens", 1100)) if topo else int(vc.get("short_max_tokens", 360)),
    }
    timeout = float(vc.get("timeout_s", 90))
    retries = max(1, int(vc.get("retries", 2)))
    last_err = ""
    for attempt in range(retries + 1):
        try:
            r = requests.post(base_url + "/chat/completions", json=payload,
                              headers={"Authorization": "Bearer " + key}, timeout=timeout)
            if r.status_code == 200:
                j = r.json()
                msg = (j.get("choices") or [{}])[0].get("message") or {}
                content = msg.get("content") or msg.get("reasoning_content") or ""
                result = _parse_json(content)
                # 输出被 max_tokens 截断时，放宽上限重试一次
                if result.get("_parse_failed") and attempt == 0:
                    payload["max_tokens"] = min(2000, int(payload["max_tokens"] * 1.8))
                    continue
                result.pop("_parse_failed", None)
                usage = j.get("usage") or {}
                try:
                    tmp = cache_path.with_suffix(".json.tmp")
                    tmp.write_text(json.dumps({
                        "sha1": sha, "result": result, "usage": usage,
                        "model": j.get("model", model),
                        "analyzed_at": datetime.now().isoformat(timespec="seconds"),
                    }, ensure_ascii=False), encoding="utf-8")
                    os.replace(tmp, cache_path)
                except Exception:
                    pass
                return {"sha1": sha, "image_file": f"data/figures/{sha}.jpg",
                        "result": result, "ocr_text": ocr_text,
                        "usage": usage, "cached": False, "size": list(size)}
            last_err = f"HTTP {r.status_code}: {r.text[:200]}"
            if r.status_code not in (429, 500, 502, 503, 504):
                break
        except Exception as e:
            last_err = str(e)[:200]
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    return {"error": last_err or "视觉模型调用失败", "sha1": sha}


def make_figure_chunk(item: FigureItem, res: dict, base_meta: dict, cfg: Config) -> Chunk | None:
    """把视觉理解 / 本地 OCR 结果转成可入库 Chunk；过滤纯装饰/无文字图片。"""
    result = res.get("result") or {}
    ocr_text = str(res.get("ocr_text") or "").strip()
    if res.get("ocr_only") or str(result.get("type") or "").lower() == "ocr":
        if len(ocr_text) < 8:
            return None
        lines = [f"【图片 OCR｜第{item.page or '?'}页｜{item.path.name}】", ocr_text[:1400]]
        if item.context:
            lines.append(f"页面线索：{item.context[:200]}")
        text = "\n".join(lines).strip()
        typ = "ocr"
    else:
        if _useless(result, cfg):
            return None
        text = _format_result(result, item.path.name, item.page, item.context)
        if ocr_text and ocr_text not in text:
            text += "\n本地 OCR 补充：" + ocr_text[:500]
        if len(text.strip()) < 24:
            return None
        typ = str(result.get("type") or "other").strip().lower()
    sha = res.get("sha1", "")
    source = str(base_meta.get("source", item.path))
    cid = sha1_short(f"{source}|image|{sha}|{item.page}|{item.index}")
    heading = f"图像{'OCR' if typ == 'ocr' else '理解'}｜第{item.page or '?'}页｜{typ}"
    embed_text = f"{item.path.stem} 图像{'OCR' if typ == 'ocr' else '理解'} {typ}\n{text}"
    meta = {
        **base_meta,
        "id": cid,
        "heading_path": heading[:512],
        "page": int(item.page or 0),
        "page_end": int(item.page or 0),
        "kind": "image",
        "is_command": False,
        "chars": len(text),
        "source": source,
        "file": base_meta.get("file") or item.path.name,
    }
    return Chunk(text=text, embed_text=embed_text, meta=meta)


def process_file_figures(path: Path, base_meta: dict, cfg: Config, force: bool = False) -> list[Chunk]:
    """对一个源文件执行图片抽取 + OCR/视觉理解，返回可入库的图片 Chunk 列表。

    供 ingest.py / worker.py 在新资料入库时调用；异常由调用方兜底，不影响文本入库。
    """
    items = extract_figures(path, cfg)
    if not items:
        return []
    from concurrent.futures import ThreadPoolExecutor, as_completed
    workers = max(1, int(vcfg(cfg).get("concurrency", 6)))
    out: list[Chunk] = []
    with ThreadPoolExecutor(max_workers=min(workers, len(items)), thread_name_prefix="vision") as ex:
        futs = {ex.submit(analyze_figure, it, cfg, force): it for it in items}
        for fut in as_completed(futs):
            it = futs[fut]
            try:
                res = fut.result()
            except Exception as e:
                logger.warning("图片理解异常 %s p%s: %s", path.name, it.page, e)
                continue
            if res.get("error") or res.get("skipped"):
                continue
            ch = make_figure_chunk(it, res, base_meta, cfg)
            if ch:
                out.append(ch)
    return out
