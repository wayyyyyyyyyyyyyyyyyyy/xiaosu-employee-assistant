# 小苏 · 公司内部 AI 助手

「小苏」是一套面向企业内部员工的知识库与工作查询助手。员工可在 **飞书** 或 **钉钉** 群聊 `@小苏` 或私聊提问，管理员通过 **Web 管理后台**维护多格式文档、排查未答上来的问题、查看链路追踪（Trace）与 Token 成本，并支持通过 **MCP Server** 接入 Claude Desktop / Cursor。

- **验证指标**：工程与协议回归 **35/35 通过**（`bash scripts/test.sh`）；内置 32 题多维度评测集（`evals/cases.json`）离线 Mock 与 `deepseek-chat` 真机实测均 **32/32 (100.0%)**（`deepseek-chat` 平均耗时 `1.65s`、总计 `118,579 tokens`、成本 `¥0.27`）；MCP 6 工具注册自检通过。
- **IM 接入特性**：支持通过 `.env` 配置接入 DeepSeek（主力）与飞书自建应用 WebSocket 长连接（无需公网域名或内网穿透），并支持备用兼容模型热切换与钉钉 Stream 长连接。

## 演示预览

> **动态演示（真实 `deepseek-chat` + 飞书长连接在线录制）**：涵盖知识库管理、跨工具考勤查询、带 `[1]` 引用流式输出、原文全文高亮抽屉、无依据拒答与多步 Trace 瀑布图。

![小苏真机操作演示](docs/assets/demo.gif)

- [下载高清演示视频（demo.mp4，约 23 秒）](docs/assets/demo.mp4)

| 多轮问答与原文全文高亮抽屉 | 全渠道日志与 Trace 链路追踪 | 多格式知识库与运营概览 |
| --- | --- | --- |
| ![对话调试与原文定位](docs/assets/admin_chat.png) | ![日志筛选与链路追踪](docs/assets/admin_logs.png) | ![知识库管理](docs/assets/admin_kb.png) |

## 系统架构

```mermaid
flowchart LR
    U1[飞书群聊 @ / 私聊] --> IM1[xiaosu/im/feishu.py<br/>WebSocket 长连接 + 交互卡片]
    U2[钉钉群聊 @ / 私聊] --> IM2[xiaosu/im/dingtalk.py<br/>Stream 长连接 + Markdown]
    IM1 --> INBOX[xiaosu/im/base.py<br/>SQLite 幂等收件箱 & 退避重试]
    IM2 --> INBOX
    INBOX -->|/internal/im| SVC[xiaosu/web/service.py<br/>统一会话隔离与调度]
    WEB[Web 管理后台 /admin/chat] -->|NDJSON 流式| SVC
    MCP[Claude / Cursor MCP Client] -->|stdio| MCPS[xiaosu/mcp/server.py]
    MCPS --> SVC

    SVC --> ENG[xiaosu/ai/engine.py<br/>原生流式 ReAct + 自动降级]
    ENG --> REG[DeepSeek / 备用模型 / Mock]
    ENG -->|search_docs| KB[xiaosu/data/kb.py<br/>BM25 + 可选向量混合检索]
    ENG -->|员工/考勤/订单/计算器| API[xiaosu/data/internal.py<br/>模拟内部系统 HTTP API]
    KB --> SRC[/source/doc_id/chunk_id<br/>原文全文定位高亮/]
    SVC --> STORE[(SQLite 审计日志 & Trace)]
```

## 技术栈

- **运行时与包管理**：Python 3.12+、[`uv`](https://docs.astral.sh/uv/)（锁定虚拟环境目录 `.venv`）
- **Web 与接口层**：FastAPI、Uvicorn、httpx（异步流式 SSE 客户端与 `MockTransport` 测试桩）、Pydantic v2
- **文档解析与检索**：`pypdf`（PDF）、`python-docx`（DOCX）、SQLite WAL、增强中文 BM25 + 行政同义词归一化 + 可选外部 `/embeddings` RRF 混合检索
- **IM 与外部工具协议**：飞书官方 `lark-oapi`（WebSocket 长连接 + Interactive Card）、钉钉 `dingtalk-stream`、官方 `FastMCP`（stdio）
- **前端与测试**：零构建原生 ESM 模块化 HTML / CSS / JS（防 XSS 转义、NDJSON 流式渲染）、`pytest` / `pytest-asyncio`

## 核心能力与关键模块

| 模块 | 实现要点 | 关键文件 |
| --- | --- | --- |
| 文档知识库 | 支持 `.md` / `.txt` / `.docx` / `.pdf`；语义边界重叠分块；SHA-256 增量去重；`revision` 并发锁防旧解析覆盖新版；删除/换版后旧 `/source/{doc_id}/{chunk_id}` 链接立即返回 404 | [kb.py](xiaosu/data/kb.py) / [extract.py](xiaosu/data/extract.py) |
| 混合检索 | 内置行政同义词归一化 + 增强 BM25 + 核心词覆盖门控（降低口语长句误杀、无关问题严格返回空）；配置 Embedding 后自动启用 RRF 混合检索 | [retrieve.py](xiaosu/data/retrieve.py) |
| 智能问答与工具 | 原生 `tool_choice="auto"` 流式 ReAct 循环，完整保留多轮历史；7 个工具自主调度（含按姓名查员工、`ast` 安全计算器）；引用编号 `[n]` 对齐与越界清理 | [engine.py](xiaosu/ai/engine.py) / [tools.py](xiaosu/ai/tools.py) |
| 多模型与容错 | 主力支持 DeepSeek（`deepseek-chat` / `deepseek-reasoner`），支持备用 OpenAI 兼容供应商热切换与 429/5xx/超时自动降级；实时估算 Token 与人民币成本 | [registry.py](xiaosu/ai/registry.py) / [provider.py](xiaosu/ai/provider.py) |
| 多端 IM 集成 | 飞书（WebSocket 长连接 + 思考占位卡原地 `patch` 更新 + `@同事` 姓名保留）与钉钉（Stream 长连接）共用 SQLite 收件箱与问答调度 | [feishu.py](xiaosu/im/feishu.py) / [dingtalk.py](xiaosu/im/dingtalk.py) |
| Web 管理后台 | 顶部运营指标、知识库拖拽上传与分段预览、多维日志筛选（一键「仅看未答上来」）、Trace 瀑布图、模型连通性探测、原文全文高亮页 | [app.py](xiaosu/web/app.py) / [admin.js](xiaosu/web/static/admin.js) |
| MCP 与可观测性 | `FastMCP` stdio 服务暴露 6 个工具；单轮全链路 `TraceSpan` 耗时记录，支持可选 OTLP / Langfuse 异步导出 | [server.py](xiaosu/mcp/server.py) / [trace.py](xiaosu/trace.py) |

## 快速启动与配置

### 1. 克隆项目与准备环境
需要 Python 3.12+ 与 [`uv`](https://docs.astral.sh/uv/)（Windows 建议使用 Git Bash 执行 `scripts/*.sh`）：

```bash
git clone https://github.com/wayyyyyyyyyyyyyyyyyyy/xiaosu-employee-assistant.git
cd xiaosu-employee-assistant
cp .env.example .env
```

按需编辑 `.env`（`.env.example` 默认 `DEFAULT_MODEL=deepseek-chat`）：
- **在线模型体验**：填写 `DEEPSEEK_API_KEY`；如需备用模型降级或向量检索，可额外配置 `SECONDARY_*` 与 `EMBEDDING_*`；
- **零 Key 离线体验**：将 `.env` 中的 `DEFAULT_MODEL` 改为 `mock`（或启动后在 Web 后台「模型与接入设置」直接切换为 `mock`）；
- **IM 长连接接入**：填写 `FEISHU_APP_ID` / `FEISHU_APP_SECRET`（步骤见 [飞书接入指南](docs/feishu_setup.md)）或钉钉凭据；未填 IM 凭据时 Web 管理台仍可独立正常启动（顶栏显示「离线」）。

配置完成后，可先执行一键连通性自检（自动校验 `.env` 中的 DeepSeek 与飞书凭据是否有效）：

```bash
bash scripts/check_env.sh
```

### 2. 一键本地启动

```bash
bash scripts/start.sh
```

首次运行会自动执行 `uv sync --locked --python 3.12` 创建 `.venv` 虚拟环境（无需手动 `pip install`）、初始化 SQLite 数据库并导入 `examples/` 下 6 份示范文档：
- 本地访问 Web 管理台与对话调试页：`http://127.0.0.1:8765`；
- 运行日志输出至 `logs/app.log`；配置 IM 凭据后桥接日志分别输出至 `logs/feishu.log`、`logs/dingtalk.log`。

### 3. 容器化部署（可选）

```bash
ADMIN_PASSWORD="你的强密码" bash scripts/deploy.sh --docker
```

- 监听非本机地址（如容器内的 `0.0.0.0`）时，后端强制开启 HTTP Basic Auth 保护；浏览器访问 `http://127.0.0.1:8765` 时**用户名为 `admin`，密码即 `ADMIN_PASSWORD`**。
- 若 `.env` 中已预先设置 `ADMIN_PASSWORD`，也可直接运行 `bash scripts/deploy.sh --docker`。

## 自动化测试、Evals 与 MCP 启动

```bash
# 运行全套单元测试、Mock LLM 协议测试、IM 集成测试、端到端验收与工程约束检查
bash scripts/test.sh

# 运行 32 题多维度自动化评测（默认离线 mock；--mode live 需已配置有效 API Key）
bash scripts/eval.sh
bash scripts/eval.sh --mode live --model deepseek-chat

# 以 MCP Server（stdio）方式启动，或执行工具注册自检
bash scripts/mcp.sh
bash scripts/mcp.sh --self-check
```

## 相关文档

- [AI 工具使用与工程复盘（AI_USAGE.md）](AI_USAGE.md)
- [项目自评（自评.md）](自评.md)
- [飞书接入指南](docs/feishu_setup.md) · [钉钉接入指南](docs/dingtalk_setup.md)
- [MCP Server 接入配置](docs/mcp_setup.md)

## Roadmap

- 接入企业统一 SSO 鉴权与文档行级/部门级权限隔离（按人员角色与部门限制检索与原文查看范围）
- 支持飞书/钉钉群内直接发送临时 PDF/DOCX 文件触发独立会话解析与即时问答
- 结合管理台「未答上来」日志一键回流至评测集，并增加可选 Cross-Encoder 检索重排
