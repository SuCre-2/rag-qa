"""FastAPI 服务：认证、资料管理（上传/任务）、检索、问答（流式）、健康检查。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path

from fastapi import (Depends, FastAPI, File, Form, HTTPException, Request,
                     Response, UploadFile)
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select

from .auth import (COOKIE_NAME, SESSION_DAYS, create_session, create_user,
                   delete_session, ensure_initial_admin, get_current_user,
                   hash_password, public_user, require_admin, verify_password)
from .config import load_config
from .db import (Conversation, Document, Job, Message, User,
                 session_factory)
from .generator import format_sources
from .evaluator import run_eval
from .service import RAGService

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("api")

cfg = load_config()
app = FastAPI(title=cfg.get_path("app.name", "网络知识问答系统"),
              version=cfg.get_path("app.version", "0.1.0"))
app.state.cfg = cfg

WEB_DIR = Path(cfg["_root"]) / "web"
ALLOWED_EXT = {".pdf", ".html", ".htm", ".md", ".markdown", ".txt"}


# ---------------- 请求体 ----------------
class AskRequest(BaseModel):
    question: str = Field(..., min_length=1)
    use_rag: bool = True
    vendor: str | None = None
    top_k: int | None = None
    temperature: float | None = None
    history: list[dict] | None = None
    conversation_id: str | None = None


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1)
    vendor: str | None = None
    top_k: int = 5
    mode: str = "hybrid"


class ReingestRequest(BaseModel):
    source: str = Field(..., min_length=1)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str = Field(..., min_length=6)


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    password: str = Field(..., min_length=6)
    role: str = "user"


class UpdateUserRequest(BaseModel):
    disabled: bool | None = None
    role: str | None = None
    password: str | None = None


class EvalRequest(BaseModel):
    count: int = 5
    qtype: str = "all"      # all / concept / command / config / cross
    qclass: str = "all"     # all / 通用 / 独有 / 版本
    seed: int | None = None
    sampling: str = "stratified"   # random / stratified / targeted
    bank: str = "base"             # base / scenario


# ---------------- 限流与并发 ----------------
_rate: dict[int, deque] = {}
_sem: asyncio.Semaphore | None = None


def _check_rate(user_id: int):
    limit = int(cfg.get_path("rate_limit.per_minute", 20))
    if limit <= 0:
        return
    now = time.time()
    dq = _rate.setdefault(user_id, deque())
    while dq and now - dq[0] > 60:
        dq.popleft()
    if len(dq) >= limit:
        raise HTTPException(429, f"请求过于频繁：每分钟最多 {limit} 次，请稍后再试")
    dq.append(now)


def _semaphore() -> asyncio.Semaphore:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(int(cfg.get_path("concurrency.max_streams", 20)))
    return _sem


@app.on_event("startup")
def _startup():
    logger.info("加载服务组件……")
    try:
        from .db import init_db
        init_db(cfg)
        ensure_initial_admin(cfg)
    except Exception as e:
        logger.error("初始化管理员失败：%s", e)
    try:
        svc = get_service()
        n = svc.vectors.count()
        logger.info("服务就绪：知识库 %d 块，后端 %s", n, svc.vectors.backend)
        if n == 0:
            logger.warning("知识库为空，请先运行：python scripts/ingest.py")
    except Exception as e:
        logger.error("服务组件加载失败（接口将返回 503）：%s", e)


def get_service() -> RAGService:
    try:
        return RAGService.get()
    except Exception as e:
        raise HTTPException(503, f"服务未就绪：{e}。请确认嵌入模型存在且已建库。")


# ---------------- 认证 ----------------
@app.post("/api/auth/login")
def login(req: LoginRequest, response: Response):
    S = session_factory(cfg)
    with S() as s:
        u = s.execute(select(User).where(User.username == req.username)).scalar_one_or_none()
    if not u or u.disabled or not verify_password(req.password, u.password_hash):
        raise HTTPException(401, "用户名或密码错误")
    token = create_session(cfg, u.id)
    response.set_cookie(COOKIE_NAME, token, max_age=SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", path="/")
    return {"user": public_user(u)}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE_NAME, "")
    if token:
        delete_session(cfg, token)
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: User = Depends(get_current_user)):
    return {"user": public_user(user)}


@app.post("/api/auth/change-password")
def change_password(req: ChangePasswordRequest, user: User = Depends(get_current_user)):
    S = session_factory(cfg)
    with S() as s:
        u = s.get(User, user.id)
        if not u or not verify_password(req.old_password, u.password_hash):
            raise HTTPException(400, "原密码错误")
        u.password_hash = hash_password(req.new_password)
        s.commit()
    return {"ok": True}


# ---------------- 用户管理（管理员） ----------------
@app.get("/api/admin/users")
def list_users(admin: User = Depends(require_admin)):
    S = session_factory(cfg)
    with S() as s:
        rows = s.execute(select(User).order_by(User.id)).scalars().all()
    return {"users": [public_user(u) | {"disabled": u.disabled} for u in rows]}


@app.post("/api/admin/users")
def admin_create_user(req: CreateUserRequest, admin: User = Depends(require_admin)):
    if req.role not in ("user", "admin"):
        raise HTTPException(400, "role 只能是 user 或 admin")
    try:
        u = create_user(cfg, req.username, req.password, req.role)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"user": public_user(u)}


@app.patch("/api/admin/users/{user_id}")
def admin_update_user(user_id: int, req: UpdateUserRequest,
                      admin: User = Depends(require_admin)):
    S = session_factory(cfg)
    with S() as s:
        u = s.get(User, user_id)
        if not u:
            raise HTTPException(404, "用户不存在")
        if u.id == admin.id and (req.disabled is True or (req.role and req.role != "admin")):
            raise HTTPException(400, "不能禁用或降级自己")
        if req.disabled is not None:
            u.disabled = req.disabled
        if req.role in ("user", "admin"):
            u.role = req.role
        if req.password:
            u.password_hash = hash_password(req.password)
        s.commit()
    return {"ok": True}


# ---------------- 资料管理 ----------------
@app.get("/api/documents")
def list_documents(user: User = Depends(get_current_user)):
    docs = get_service().list_documents()
    return {"total": len(docs), "documents": docs}


@app.post("/api/documents/upload")
async def upload_document(file: UploadFile = File(...), vendor: str = Form("general"),
                          doc_type: str = Form("手册"),
                          admin: User = Depends(require_admin)):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(400, f"不支持的文件类型：{ext}（仅支持 PDF/HTML/MD/TXT）")
    max_mb = float(cfg.get_path("upload.max_mb", 50))
    upload_root = Path(cfg.get_path("upload.dir", "D:/Desktop/RAG语料库/07-用户上传"))
    vendor_dir = upload_root / vendor
    vendor_dir.mkdir(parents=True, exist_ok=True)

    safe_name = Path(file.filename).name.replace("\\", "_").replace("/", "_")
    target = vendor_dir / safe_name
    h = hashlib.sha256()
    size = 0
    data = await file.read()
    size = len(data)
    if size > max_mb * 1024 * 1024:
        raise HTTPException(413, f"文件超过 {max_mb} MB 限制")
    h.update(data)

    S = session_factory(cfg)
    with S() as s:
        dup = s.execute(select(Document).where(Document.sha256 == h.hexdigest(),
                                               Document.status == "done")).scalar_one_or_none()
        if dup:
            raise HTTPException(409, f"文件已存在（{dup.filename}）")
        if target.exists():
            target = vendor_dir / f"{target.stem}_{uuid.uuid4().hex[:6]}{ext}"
        target.write_bytes(data)
        doc = Document(filename=target.name, stored_path=str(target),
                       source_key=str(target), vendor=vendor, doc_type=doc_type,
                       version="用户上传", size_bytes=size, sha256=h.hexdigest(),
                       chunks_count=0, status="pending", uploaded_by=admin.id)
        s.add(doc)
        s.flush()
        job = Job(kind="ingest", payload={"document_id": doc.id}, status="pending")
        s.add(job)
        s.commit()
        return {"document_id": doc.id, "job_id": job.id, "status": "pending",
                "file": target.name}


@app.delete("/api/documents")
def delete_document(source: str, admin: User = Depends(require_admin)):
    try:
        return get_service().delete_document(source)
    except Exception as e:
        raise HTTPException(500, f"删除失败：{e}")


@app.post("/api/documents/reingest")
def reingest_document(req: ReingestRequest, admin: User = Depends(require_admin)):
    try:
        return get_service().reingest_document(req.source)
    except FileNotFoundError:
        raise HTTPException(404, f"文件不存在：{req.source}")
    except Exception as e:
        raise HTTPException(500, f"重新入库失败：{e}")


# ---------------- 会话（持久化到 MySQL） ----------------
class ConversationCreate(BaseModel):
    title: str = "新对话"


@app.get("/api/conversations")
def list_conversations(user: User = Depends(get_current_user)):
    S = session_factory(cfg)
    with S() as s:
        rows = s.execute(select(Conversation).where(Conversation.user_id == user.id)
                         .order_by(Conversation.updated_at.desc(), Conversation.id.desc())).scalars().all()
    return {"conversations": [
        {"id": c.id, "title": c.title,
         "created_at": c.created_at.isoformat() if c.created_at else "",
         "updated_at": c.updated_at.isoformat() if c.updated_at else ""} for c in rows]}


@app.post("/api/conversations")
def create_conversation(req: ConversationCreate, user: User = Depends(get_current_user)):
    cid = uuid.uuid4().hex[:32]
    S = session_factory(cfg)
    with S() as s:
        c = Conversation(id=cid, user_id=user.id, title=req.title or "新对话")
        s.add(c)
        s.commit()
    return {"id": cid, "title": c.title}


@app.get("/api/conversations/{cid}")
def get_conversation(cid: str, user: User = Depends(get_current_user)):
    S = session_factory(cfg)
    with S() as s:
        c = s.get(Conversation, cid)
        if not c or c.user_id != user.id:
            raise HTTPException(404, "会话不存在")
        msgs = s.execute(select(Message).where(Message.conversation_id == cid)
                         .order_by(Message.id)).scalars().all()
    return {"id": c.id, "title": c.title,
            "messages": [{"role": m.role, "text": m.content,
                          "sources": m.sources or [], "elapsed_ms": m.elapsed_ms} for m in msgs]}


@app.delete("/api/conversations/{cid}")
def delete_conversation(cid: str, user: User = Depends(get_current_user)):
    S = session_factory(cfg)
    with S() as s:
        c = s.get(Conversation, cid)
        if not c or c.user_id != user.id:
            raise HTTPException(404, "会话不存在")
        s.execute(Message.__table__.delete().where(Message.conversation_id == cid))
        s.delete(c)
        s.commit()
    return {"ok": True}


# ---------------- 随机抽题评测 ----------------
@app.post("/api/eval/run")
async def eval_run(req: EvalRequest, admin: User = Depends(require_admin)):
    s = get_service()

    async def sse():
        async for ev in run_eval(cfg, s, req.count, req.qtype, req.qclass,
                                 seed=req.seed, sampling=req.sampling, bank=req.bank):
            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# ---------------- 问答与检索 ----------------
@app.get("/api/health")
def health():
    s = get_service()
    return {"status": "ok", **s.stats()}


@app.get("/api/stats")
def stats():
    return RAGService.get().stats()


@app.post("/api/search")
def search(req: SearchRequest, user: User = Depends(get_current_user)):
    s = get_service()
    hits = s.search(req.query, req.vendor, req.top_k, req.mode)
    return {"hits": format_sources(hits)}


def _conv_owned(conv_id: str, user_id: int) -> bool:
    S = session_factory(cfg)
    with S() as sess:
        c = sess.get(Conversation, conv_id)
        return bool(c and c.user_id == user_id)


def _save_turn(conv_id: str, question: str, answer: str, sources: list, elapsed_ms: int):
    S = session_factory(cfg)
    with S() as sess:
        c = sess.get(Conversation, conv_id)
        if not c:
            return
        if c.title == "新对话":
            c.title = question[:20]
        c.updated_at = datetime.now()
        sess.add(Message(conversation_id=conv_id, role="user", content=question))
        sess.add(Message(conversation_id=conv_id, role="ai", content=answer,
                         sources=sources, elapsed_ms=elapsed_ms))
        sess.commit()


@app.post("/api/ask")
async def ask(req: AskRequest, user: User = Depends(get_current_user)):
    s = get_service()
    _check_rate(user.id)

    # 会话归属校验（放线程池，避免同步 DB 阻塞事件循环）
    conv_id = req.conversation_id
    if conv_id:
        if not await asyncio.to_thread(_conv_owned, conv_id, user.id):
            raise HTTPException(404, "会话不存在")

    async def sse():
        sources: list = []
        answer = ""
        done_ev: dict = {}
        async with _semaphore():
            async for ev in s.astream(req.question, req.use_rag, req.vendor,
                                      req.top_k, req.temperature, req.history):
                if ev["type"] == "delta":
                    answer += ev["text"]
                elif ev["type"] == "sources":
                    sources = ev["sources"]
                elif ev["type"] == "done":
                    done_ev = ev
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            # 落库：用户消息 + 助手消息（线程池执行，避免阻塞事件循环）
            if conv_id:
                try:
                    await asyncio.to_thread(
                        _save_turn, conv_id, req.question, answer, sources,
                        int(done_ev.get("generation_ms", 0)))
                except Exception as e:
                    logger.warning("保存会话失败：%s", str(e)[:120])

    return StreamingResponse(sse(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.get("/")
def index():
    f = WEB_DIR / "index.html"
    if not f.exists():
        raise HTTPException(404, "web/index.html 不存在")
    # 防止浏览器缓存旧入口页，构建后刷新即可拿到新前端
    return FileResponse(f, headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
