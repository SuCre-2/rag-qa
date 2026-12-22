# 基于 RAG 的网络知识问答系统

基于固定流水线 RAG 的网络知识问答系统：资料解析分块 → 图片 OCR + 拓扑/图示视觉理解 → BGE-M3 向量 + BM25 混合检索 → RRF 融合 → DeepSeek 流式生成带引用来源的答案。后端使用 FastAPI + MySQL 8（唯一真源）+ 后台 worker，前端使用 Vue 3 + Vite，支持用户认证、管理员资料上传与异步入库、独立题库评测页（知识问答 60 题 + 拓扑场景 60 题）。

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
scripts/        入库、图片 OCR/视觉入库、worker、健康检查、压测、评测与抗诱导测试脚本
data/eval/      知识问答 60 题 CSV、拓扑场景 60 题 JSON、模拟器计划与评测结果
config.yaml     全部运行参数
requirements.txt
setup.bat / start.bat / start_worker.bat
```

## 图片 OCR / 拓扑场景评测

```bat
:: 全语料图片 OCR + 拓扑/图示视觉理解（增量入库，不删除文本片段）
python scripts\ingest_figures.py
python scripts\ingest_figures.py --source 09-拓扑场景 --ext md

:: 拓扑场景 60 题自动约束判分 + 人工评审表导出
python scripts\topology_eval.py
```

- 本地 OCR 使用 Windows 内置 OCR（`app/winocr.py`），全语料图片都提取文字；
- 拓扑/图示上下文图片再调用 DeepSeek 多模态接口理解节点、接口、连线与标注；
- 结果按图片 sha1 缓存在 `data/vision_cache/`、`data/ocr_cache/`（不提交）；
- 知识问答 60 题 `data/eval/questions_v2.csv` 已按 8 个知识主题重编（网络基础 8 / 以太网交换 10 / IP 子网 8 / 路由 10 / 应用服务 8 / 无线 5 / 性能故障 6 / 多厂商差异 5），题型为概念理解、原理解释、资料查证、知识比较。
- 拓扑场景题库 `data/eval/topology_scenarios.json` 含 12 个拓扑 × 5 类场景共 60 题；评测输出三层结果：`three_layer_eval_report.json`（自动要点全中率/依赖三态、四维加权分、回答级实际结果验证覆盖率与 pending 计数）、`scenario_comprehensive_scores.csv`、`actual_result_verification.csv`；验证记录登记在 `data/eval/verification_records.json`，权重 20%/25%/40%/15% 为建议值，待指导教师确认。

## 说明

- `models/`（本地 BGE-M3 模型）、`data/index/`（本地索引快照）、`.env`（API Key）已被 `.gitignore` 排除，不随仓库提交。
- 语料与上传资料位于本地语料目录，仅用于本地/校内研究，不进入本仓库。
- 系统角色仅普通用户与管理员；未登录只能访问登录页与健康检查接口。
