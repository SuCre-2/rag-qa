"""本地图片文字 OCR：使用 Windows 内置 OCR（zh-Hans-CN / 英文），无常驻模型下载。

通过常驻 PowerShell 子进程批量识别，单张约 50–200ms；用于全语料图片兜底文本提取。
"""
from __future__ import annotations

import atexit
import json
import logging
import re
import subprocess
import threading
import unicodedata
from pathlib import Path

logger = logging.getLogger("winocr")


def clean_ocr_text(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = s.replace("／", "/").replace("：", ":").replace("－", "-")
    # 去掉中文字符之间被 OCR 插入的空格
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n+", "\n", s)
    return s.strip()


class WinOCR:
    def __init__(self):
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._script = Path(__file__).with_name("winocr_worker.ps1")
        self._failed = False

    def _start(self):
        if self._proc and self._proc.poll() is None:
            return
        if not self._script.exists():
            raise RuntimeError("winocr_worker.ps1 不存在")
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self._script)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def recognize(self, image_path: str | Path) -> str:
        if self._failed:
            return ""
        path = str(image_path)
        with self._lock:
            try:
                self._start()
                self._proc.stdin.write(path + "\n")
                self._proc.stdin.flush()
                line = self._proc.stdout.readline()
                if not line:
                    raise RuntimeError("WinOCR 子进程无输出")
                obj = json.loads(line)
                if not obj.get("ok"):
                    logger.debug("WinOCR 失败 %s: %s", path, obj.get("error"))
                    return ""
                return clean_ocr_text(obj.get("text") or "")
            except Exception as e:
                logger.warning("WinOCR 调用失败：%s", e)
                try:
                    if self._proc:
                        self._proc.kill()
                except Exception:
                    pass
                self._proc = None
                self._failed = True
                return ""

    def close(self):
        try:
            if self._proc and self._proc.poll() is None:
                self._proc.stdin.write("__EXIT__\n")
                self._proc.stdin.flush()
                self._proc.wait(timeout=2)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        self._proc = None


_OCR = WinOCR()
atexit.register(_OCR.close)


def ocr_image(path: str | Path) -> str:
    return _OCR.recognize(path)
