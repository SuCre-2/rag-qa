"""MySQL 数据层：所有业务数据的唯一真源（SQLAlchemy 2.0）。

密码不写进项目配置，按以下顺序读取：
  1. 环境变量 MYSQL_PASSWORD
  2. 用户目录下的 ~/.net_rag_secret（KEY=VALUE 格式）
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import (JSON, Boolean, DateTime, ForeignKey, Index, Integer,
                        LargeBinary, String, Text, create_engine, func, select)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .config import Config


def _read_secret() -> str:
    p = Path.home() / ".net_rag_secret"
    if not p.exists():
        return ""
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.startswith("MYSQL_PASSWORD="):
            return line.split("=", 1)[1].strip()
    return ""


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="user")   # user / admin
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class UserSession(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(String(512))
    source_key: Mapped[str] = mapped_column(String(512), unique=True, index=True)  # 词料相对/原始路径
    vendor: Mapped[str] = mapped_column(String(32), default="general")
    doc_type: Mapped[str] = mapped_column(String(32), default="手册")
    version: Mapped[str] = mapped_column(String(64), default="-")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), index=True, default="")
    chunks_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending/parsing/embedding/done/failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class ChunkRow(Base):
    __tablename__ = "chunks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text)
    heading_path: Mapped[str] = mapped_column(String(512), default="")
    page: Mapped[int] = mapped_column(Integer, default=0)
    page_end: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(16), default="text")
    is_command: Mapped[bool] = mapped_column(Boolean, default=False)
    chars: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(512), default="")
    file: Mapped[str] = mapped_column(String(255), default="")
    vendor: Mapped[str] = mapped_column(String(32), default="general")
    doc_type: Mapped[str] = mapped_column(String(32), default="手册")
    version: Mapped[str] = mapped_column(String(64), default="-")
    embedding: Mapped[bytes] = mapped_column(LargeBinary)   # float32 1024 = 4096 bytes
    tokens: Mapped[str] = mapped_column(Text, default="[]")  # JSON list（BM25 用，启动免重算）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    __table_args__ = (
        Index("ix_chunks_vendor", "vendor"),
        Index("ix_chunks_kind", "kind"),
    )


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="新对话")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))          # user / ai
    content: Mapped[str] = mapped_column(Text)
    sources: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    elapsed_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32))          # ingest / reingest / delete
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending/running/done/failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Meta(Base):
    __tablename__ = "meta"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), default="")


# --------------------------------------------------------------------------
# 引擎
# --------------------------------------------------------------------------
_engine = None
_SessionLocal = None


def database_url(cfg: Config) -> str:
    d = cfg.get("database", {})
    pwd = os.environ.get("MYSQL_PASSWORD") or _read_secret()
    from urllib.parse import quote_plus
    return (f"mysql+pymysql://{d.get('user', 'root')}:{quote_plus(pwd)}@"
            f"{d.get('host', '127.0.0.1')}:{d.get('port', 3306)}/"
            f"{d.get('name', 'net_rag')}?charset=utf8mb4")


def get_engine(cfg: Config):
    global _engine, _SessionLocal
    if _engine is None:
        d = cfg.get("database", {})
        _engine = create_engine(
            database_url(cfg),
            pool_size=int(d.get("pool_size", 5)),
            max_overflow=int(d.get("max_overflow", 10)),
            pool_recycle=3600,
            pool_pre_ping=True,
            future=True,
        )
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _engine


def session_factory(cfg: Config):
    get_engine(cfg)
    return _SessionLocal


def init_db(cfg: Config) -> None:
    """建表（幂等）"""
    Base.metadata.create_all(get_engine(cfg))


def get_meta(cfg: Config, key: str, default: str = "") -> str:
    S = session_factory(cfg)
    with S() as s:
        row = s.get(Meta, key)
        return row.value if row else default


def bump_index_version(cfg: Config) -> int:
    """资料变更后调用：索引版本 +1，供各 worker 检测重载"""
    S = session_factory(cfg)
    with S() as s:
        row = s.get(Meta, "index_version")
        val = int(row.value) if row else 0
        val += 1
        if row:
            row.value = str(val)
        else:
            s.add(Meta(key="index_version", value=str(val)))
        s.commit()
        return val


# --------------------------------------------------------------------------
# 向量编解码
# --------------------------------------------------------------------------
def encode_vec(v: np.ndarray) -> bytes:
    return np.asarray(v, dtype="<f4").tobytes()


def decode_vec(b: bytes) -> np.ndarray:
    return np.frombuffer(b, dtype="<f4").astype(np.float32)
