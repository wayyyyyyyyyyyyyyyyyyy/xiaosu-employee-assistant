# 面试现场修改与代码审查速查手册

面试时通常会在 IM 测试群跑完 1–10 题后，随机让你**现场改一处代码**（例如新增一个工具、修改 Prompt 或调整后台展示）。下面按场景给出精确文件路径：

## 1. 如何新增一个工具（例如：查会议室 / 查报销进度）？
只需要改 **3 个位置**：
1. **声明工具 Schema**：在 `xiaosu/ai/schemas.py` 的 `TOOLS` 列表里追加 `_fn("工具名", "清晰描述何时调用", {...})`。
2. **实现业务路由或执行逻辑**：
   - 若是外部/内部业务 API，在 `xiaosu/data/internal.py` 加路由并在 `xiaosu/web/service.py` 的 `AssistantService.execute_tool` 添加分支；
   - 若是纯本地工具（像 `calculator`），直接在 `xiaosu/ai/tools.py` 的 `execute_tool` 处理。
3. **（可选）更新离线 Mock**：若希望无 API Key 的 `evals` 也覆盖它，在 `xiaosu/ai/mock.py` 加对应触发规则。

## 2. 如何修改系统 Prompt / 拒答话术 / 模型参数？
- 系统提示词与默认拒答/澄清文案：`xiaosu/ai/schemas.py`（`SYSTEM_PROMPT`、`NO_INFO_TEXT`、`CLARIFY_TEXT`）
- 供应商价格、默认超时与备用模型注册：`xiaosu/config.py` & `xiaosu/ai/registry.py`
- 流式循环步数上限（默认 5 步）与自动降级逻辑：`xiaosu/ai/engine.py`

## 3. 如何修改知识库切分或检索阈值？
- 分块长度与重叠窗口：`xiaosu/data/extract.py`（`CHUNK_SIZE = 450`、`CHUNK_OVERLAP = 80`）
- 同义词表与 BM25 门控：`xiaosu/data/retrieve.py`（`_SYNONYMS`、`bm25_rank`）

## 4. 如何调整飞书卡片样式或 Web 后台？
- 飞书 Interactive Card 样式与按钮：`xiaosu/im/feishu_card.py`
- 飞书 `@` 解析与原位 `patch` 更新：`xiaosu/im/feishu.py`
- Web 管理台页面结构、样式与交互：`xiaosu/web/static/` 下 5 个独立文件（零编译，改完刷新浏览器即时生效）。
