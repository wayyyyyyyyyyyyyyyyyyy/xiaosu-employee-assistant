# 小苏 · 公司内部 AI 助手

「小苏」是一套面向企业内部员工的智能知识库与业务查询助手。员工可在 **飞书** 或 **钉钉** 群聊 `@小苏` / 私聊提问，管理员通过 **Web 管理后台**维护多格式知识库文档、排查未答上来的问题、查看链路追踪（Trace）与 Token 成本，并支持通过 **MCP Server** 接入 Claude Desktop / Cursor。

- **演示视频（26 秒）**：[观看或下载完整操作演示](docs/assets/demo.mp4)
- **自动化验收**：全套工程与协议回归 **35/35 通过**、Mock 与 DeepSeek 实测多维度评测集 **32/32 (100.0%)**（`deepseek-chat` 平均耗时 `1.65s`、`118,579 tokens`、总成本 `¥0.27`）、MCP 服务 6 工具自检通过。
- **线上真机切换**：已完成 `.env` 实配与飞书自建应用 `小苏`（`cli_ab9ba3dd14799c03`）长连接（`Long Connection`）事件订阅接入，可直接在测试群 `@小苏` 或使用 Web 控制台实测（步骤见 [飞书接入指南](docs/feishu_setup.md)）。

## 界面预览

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

## 核心能力与工程特性

| 模块 | 实现要点 | 关键文件 |
| --- | --- | --- |
| 文档知识库 | 支持 `.md` / `.txt` / `.docx` / `.pdf`；语义边界重叠分块；SHA-256 增量去重；`revision` 并发锁防旧解析覆盖新版；删除/换版后老引用立即 404 | [kb.py](xiaosu/data/kb.py) / [extract.py](xiaosu/data/extract.py) |
| 混合检索 | 内置行政同义词归一化 + 增强 BM25 + 核心词覆盖门控（长口语不误杀，无关问题严格拒答）；配置 Embedding 后自动启用 RRF 混合检索 | [retrieve.py](xiaosu/data/retrieve.py) |
| 智能问答与工具 | 原生 `tool_choice="auto"` 流式 ReAct 循环，完整保留多轮历史；7 个工具自主调度（含按姓名查员工、`ast` 安全计算器）；引用编号 `[n]` 对齐与越界清理 | [engine.py](xiaosu/ai/engine.py) / [tools.py](xiaosu/ai/tools.py) |
| 多模型与容错 | 主力集成 DeepSeek（`deepseek-chat` / `deepseek-reasoner`），支持备用 OpenAI 兼容供应商热切换与 429/5xx/超时自动降级；实时估算 Token 与人民币成本 | [registry.py](xiaosu/ai/registry.py) / [provider.py](xiaosu/ai/provider.py) |
| 多端 IM 集成 | 飞书（WebSocket 长连接 + 思考占位卡原地 `patch` 更新 + `@同事` 姓名保留）与钉钉（Stream 长连接）100% 复用共享收件箱与问答后端 | [feishu.py](xiaosu/im/feishu.py) / [dingtalk.py](xiaosu/im/dingtalk.py) |
| Web 管理后台 | 模块化零构建前端：顶部运营指标、知识库拖拽上传与分段预览、多维日志筛选（一键「仅看未答上来」）、Trace 瀑布图、模型连通性探测、原文全文高亮页 | [app.py](xiaosu/web/app.py) / [admin.js](xiaosu/web/static/admin.js) |
| MCP 与可观测性 | 官方 `FastMCP` stdio 服务暴露 6 个工具；单轮请求全链路 `TraceSpan` 耗时记录，支持可选 OTLP / Langfuse 异步导出 | [server.py](xiaosu/mcp/server.py) / [trace.py](xiaosu/trace.py) |

## 快速启动与配置

### 1. 环境准备
需要 Python 3.12+ 与 [uv](https://docs.astral.sh/uv/) 包管理器（Windows 建议使用 Git Bash 执行 `.sh` 脚本）。

```bash
cp .env.example .env
```

在 `.env` 中填入 DeepSeek 与飞书凭据：
- `DEFAULT_MODEL=deepseek-chat`
- `DEEPSEEK_API_KEY=你的密钥`
- `FEISHU_APP_ID=...` 与 `FEISHU_APP_SECRET=...`（详细步骤见 [飞书接入指南](docs/feishu_setup.md)）
- 若暂未填 API Key，可在 Web 后台「模型与接入设置」中切换为 `mock` 本地离线体验。

### 2. 一键启动

```bash
bash scripts/start.sh
```

启动后访问 `http://127.0.0.1:8765`：
- 首次运行会自动创建 `.venv`、初始化 SQLite 并导入 `examples/` 下 6 份制度文档；
- 应用日志输出到 `logs/app.log`、飞书日志到 `logs/feishu.log`。

### 3. 容器化部署（可选）

```bash
ADMIN_PASSWORD="你的强密码" bash scripts/deploy.sh --docker
```

## 自动化测试、32 题 Evals 与 MCP 启动

```bash
# 运行全套单元测试、Mock LLM 协议测试、IM 集成测试、端到端验收与工程规范检查
bash scripts/test.sh

# 运行 32 题多维度自动化评测（默认离线 mock；加 --mode live 可实测 DeepSeek）
bash scripts/eval.sh
bash scripts/eval.sh --mode live --model deepseek-chat

# 以 MCP Server（stdio）方式运行，供 Claude Desktop / Cursor 调用
bash scripts/mcp.sh
```

## 相关文档

- [AI 工具使用与工程复盘（AI_USAGE.md）](AI_USAGE.md)
- [项目自评（自评.md）](自评.md)
- [飞书测试群接入步骤](docs/feishu_setup.md) · [钉钉接入步骤](docs/dingtalk_setup.md)
- [MCP 接入配置](docs/mcp_setup.md) · [面试现场修改速查指南](docs/interview_guide.md)

## Roadmap

- 接入企业统一 SSO 鉴权与文档行级/部门级权限隔离（不同部门仅检索授权制度）
- 飞书/钉钉群内直接上传 PDF/DOCX 文件触发临时解析与即时问答
- 引入真实员工 bad case 回流标注闭环与 Cross-Encoder 检索重排
