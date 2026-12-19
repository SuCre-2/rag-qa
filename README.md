# 基于 RAG 的网络知识问答系统

基于固定流水线 RAG 的网络知识问答系统：资料解析分块 → BGE-M3 向量 + BM25 混合检索 → RRF 融合 → DeepSeek 流式生成带引用来源的答案。后端使用 FastAPI + MySQL 8（唯一真源）+ 后台 worker，前端使用 Vue 3 + Vite，支持用户认证、管理员资料上传与异步入库、独立题库评测页。

## 快速开始

```bat
cd D:\Desktop\rag-qa

:: 1. 首次环境（Python 依赖 / CUDA torch / .env）
setup.bat

:: 2. 配置环境变量：DEEPSEEK_API_KEY、MYSQL_PASSWORD（不写入仓库）
::    参考 .env.example 与本地配置说明

:: 3. 启动 API（后台）
start.bat
::    或终端：python -m uvicorn app.api:app --port 8000

:: 4. 启动入库 worker（上传资料需要）
start_worker.bat
```

浏览器打开 <http://127.0.0.1:8000>。首次启动会自动创建管理员账号，登录后请及时修改密码。

## 目录结构

```
app/            后端：认证、解析、分块、向量化、检索、生成、接口与数据层
  prompts/      系统提示词（RAG / 不检索对照）
frontend/       Vue 3 + Vite 源码
web/            前端构建产物（后端托管）
scripts/        入库、worker、健康检查、压测、评测与抗诱导测试脚本
data/eval/      题库 CSV 与评测结果（索引与运行日志不提交）
config.yaml     全部运行参数
requirements.txt
setup.bat / start.bat / start_worker.bat
```

## 说明

- `models/`（本地 BGE-M3 模型）、`data/index/`（本地索引快照）、`.env`（API Key）已被 `.gitignore` 排除，不随仓库提交。
- 语料与上传资料位于本地语料目录，仅用于本地/校内研究，不进入本仓库。
- 系统角色仅普通用户与管理员；未登录只能访问登录页与健康检查接口。
