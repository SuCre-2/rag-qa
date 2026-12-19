"""用户认证与权限：bcrypt 密码 + 数据库会话 Token（httpOnly Cookie）。"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
from datetime import datetime, timedelta

import bcrypt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select

from .config import Config
from .db import User, UserSession, session_factory

logger = logging.getLogger(__name__)

COOKIE_NAME = "rag_session"
SESSION_DAYS = 7


# ---------------- 密码 ----------------
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("ascii"))
    except Exception:
        return False


# ---------------- 用户 ----------------
def find_user(cfg: Config, username: str) -> User | None:
    S = session_factory(cfg)
    with S() as s:
        return s.execute(select(User).where(User.username == username)).scalar_one_or_none()


def create_user(cfg: Config, username: str, password: str, role: str = "user") -> User:
    S = session_factory(cfg)
    with S() as s:
        if s.execute(select(User).where(User.username == username)).scalar_one_or_none():
            raise ValueError(f"用户名已存在：{username}")
        u = User(username=username, password_hash=hash_password(password), role=role)
        s.add(u)
        s.commit()
        s.refresh(u)
        return u


def ensure_initial_admin(cfg: Config) -> None:
    """首次启动：没有管理员则自动创建一个。"""
    S = session_factory(cfg)
    with S() as s:
        n_admin = s.scalar(select(func.count()).select_from(User).where(User.role == "admin")) or 0
        if n_admin:
            return
        username = os.environ.get("ADMIN_USERNAME", "admin")
        password = os.environ.get("ADMIN_PASSWORD", "Admin@2026")
        if s.execute(select(User).where(User.username == username)).scalar_one_or_none():
            return
        s.add(User(username=username, password_hash=hash_password(password), role="admin"))
        s.commit()
        logger.warning("已创建初始管理员：%s / %s（请登录后修改密码）", username, password)


# ---------------- 会话 ----------------
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(cfg: Config, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    S = session_factory(cfg)
    with S() as s:
        s.add(UserSession(token_hash=_token_hash(token), user_id=user_id,
                          expires_at=datetime.now() + timedelta(days=SESSION_DAYS)))
        s.commit()
    return token


def delete_session(cfg: Config, token: str) -> None:
    S = session_factory(cfg)
    with S() as s:
        row = s.get(UserSession, _token_hash(token))
        if row:
            s.delete(row)
            s.commit()


def user_from_token(cfg: Config, token: str) -> User | None:
    if not token:
        return None
    S = session_factory(cfg)
    with S() as s:
        row = s.get(UserSession, _token_hash(token))
        if not row or row.expires_at < datetime.now():
            return None
        u = s.get(User, row.user_id)
        if not u or u.disabled:
            return None
        # 交给外部使用前脱敏：只返回普通对象字段
        return User(id=u.id, username=u.username, password_hash="", role=u.role,
                    disabled=u.disabled, created_at=u.created_at)


def _token_from_request(request: Request) -> str:
    token = request.cookies.get(COOKIE_NAME, "")
    if not token:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    return token


def get_current_user(request: Request) -> User:
    cfg: Config = request.app.state.cfg
    user = user_from_token(cfg, _token_from_request(request))
    if not user:
        raise HTTPException(401, "未登录或登录已过期")
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "需要管理员权限")
    return user


def public_user(u: User) -> dict:
    return {"id": u.id, "username": u.username, "role": u.role,
            "created_at": u.created_at.isoformat() if u.created_at else ""}
