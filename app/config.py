"""配置加载：config.yaml + .env 环境变量。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"


def _load_dotenv(path: Path) -> None:
    """极简 .env 解析，避免额外依赖。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


class Config(dict):
    """支持 cfg["a"]["b"] 与 cfg.get_path("a.b", default) 两种写法。"""

    def get_path(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    @property
    def root(self) -> Path:
        return ROOT

    def resolve(self, p: str | Path) -> Path:
        p = Path(p)
        return p if p.is_absolute() else (ROOT / p)


def load_config(path: str | Path | None = None) -> Config:
    _load_dotenv(ROOT / ".env")
    cfg_path = Path(path) if path else CONFIG_PATH
    with open(cfg_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    cfg = Config(data)
    # 环境变量优先，便于答辩现场切换
    if os.environ.get("DEEPSEEK_API_KEY"):
        cfg.setdefault("generation", {})["api_key"] = os.environ["DEEPSEEK_API_KEY"]
    if os.environ.get("DEEPSEEK_BASE_URL"):
        cfg["generation"]["base_url"] = os.environ["DEEPSEEK_BASE_URL"]
    if os.environ.get("DEEPSEEK_MODEL"):
        cfg["generation"]["model"] = os.environ["DEEPSEEK_MODEL"]
    cfg["_root"] = str(ROOT)
    return cfg
