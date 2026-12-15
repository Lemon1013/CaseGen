# CaseGen 知识检索 Agent 部署

本 bundle 提供 `casegen-retrieval` preset 与它的只读 MCP 工具守卫，支持 Django Wiki 与 WeKnora 的多轮需求拆解、章节原文补读和跨模块去噪，并输出 `retrieval-result.v1` 结构化 JSON。

## 1. 启用外部知识库（wikiprj）只读 MCP

`wikiprj` 已内置无状态 Streamable HTTP 只读 MCP（路径 `/api/mcp/`，协议版本 `2025-03-26`）。在 `wikiprj/backend/.env` 中配置强随机 Bearer Token 并重启 `wikiprj`：

```dotenv
WIKI_MCP_TOKEN=<strong-random-token>
```

> 安全提示：不要提交真实 `WIKI_MCP_TOKEN` 到代码仓库，也不要在日志中打印该值。

## 2. 在 DSH 中注册 MCP 客户端并安装本 bundle

1. 在目标 DSH 的 MCP 管理入口（或 profile MCP 配置）添加只读知识库 MCP：
   - `serverName`: `casegen_wiki`
   - `transport`: `streamable-http`
   - `url`: `http://127.0.0.1:8091/api/mcp/`（按实际 `wikiprj` 地址调整）
   - `headers.Authorization`: `Bearer <WIKI_MCP_TOKEN>`（建议使用环境变量或 DSH 面板脱敏存储）
   - `toolCallTimeoutMs`: `60000`
2. 通过 DSH 插件管理入口安装本目录 bundle（`@local/dsh-casegen-retrieval-preset`），确认：
   - `GET <DSH_BASE_URL>/presets` 返回列表包含 `casegen-retrieval`。
   - `mcp__casegen_wiki__wiki_search` 与 `mcp__casegen_wiki__wiki_read_evidence` 已可用。

守卫 `retrieval-tool-restrict.mjs` 及 `retrieval-scope.mjs` 随本包发布，仅约束 `casegen-retrieval` preset，不影响其他 preset。CaseGen 在每次检索的独立工作目录中写入 `.casegen-retrieval-scope.json`，包含本任务绑定的知识库 ID、MCP 服务名、执行 ID 与调用预算；模型只能看到搜索与阅读工具，不能改写范围文件。

- Django：仅放行对应服务的 `wiki_search` / `wiki_read_evidence`，调用前核对 `projectId`。
- WeKnora：仅放行对应服务的 `search_knowledge` / `read_document`。搜索必须显式传入非空 `knowledge_base_ids` 且全部属于本任务绑定；省略、空数组、名称、越界 ID 均被拒绝，不会退回全库检索。DSH 在守卫执行前冻结参数，所以不在守卫中修改参数，改由任务提示词要求显式传入。
- `read_document` 只能使用本任务已通过受限搜索返回并经 `structuredContent` 确认的文档 ID；搜索的 `knowledge_ids` 筛选同样只能使用已验证文档。
- 禁止知识库枚举、`ask`、文件读写、Shell、代码执行、子代理等工具。搜索与阅读合计最多 24 次，也遵守任务传入的更小预算。
- 范围文件缺失、损坏或配置冲突时，不暴露任何检索工具，也不启用全库兜底。
- 守卫通过 DSH `tools/result` 回调读取原始 `structuredContent`，写入私有 `.casegen-retrieval-ledger.json`。CaseGen 根据执行 ID、服务名、库 ID 与片段 UUID 核验该账本，不使用模型文本或 XML 展示文本证明来源。旧 preset 未生成账本时，WeKnora 检索明确失败为 `scope_verification`，包括返回无命中的情况。

**WeKnora 接入**：在 DSH 中注册 `serverName=weknora` 的 Streamable HTTP MCP，使用 WeKnora 端点与 Bearer 凭据；在 CaseGen 当前空间绑定目标 WeKnora 知识库。CaseGen 知识源配置的 `mcp_server_name` 默认是 `weknora`，改名时须与 DSH 一致。每个任务从自身空间读取绑定范围，不改动共享 MCP 的全局配置；多个空间可并发使用同一端点。不同 WeKnora 实例应分别注册不同的 DSH 服务名。

**部署前提**：CaseGen 与 DSH 必须共享检索工作目录（同一主机或一致路径的共享挂载），DSH 的 `agent.session.header.cwd` 必须指向该目录，并支持 `tools/result` 的 canonical `result.value.structuredContent`。工作目录不可共享时，此版本不能保证范围与账本传递，应保持标准检索，不能仅靠提示词声称隔离已生效。

升级至本 bundle **1.1.0** 时，需同时带上 `retrieval-scope.mjs` 和更新后的 preset。已注册 WeKnora MCP 不等于已加载新版守卫；通过 DSH 插件管理入口重新加载 bundle 后再创建新的检索任务。原有 Agent 会话不复用新任务范围。

DSH Electron 管理的 `desktop` profile 应使用 Electron 提供的插件管理 / Skill & MCP 面板入口，不要直接破坏性改写 profile 受管文件。

## 3. 配置 CaseGen 后端

在 CaseGen 后端 `.env` 中配置并重启后端：

```dotenv
RETRIEVAL_EXECUTOR=dsh
RETRIEVAL_AGENT_PRESET=casegen-retrieval
RETRIEVAL_AGENT_MODEL=
RETRIEVAL_AGENT_TIMEOUT_SEC=300
RETRIEVAL_AGENT_MAX_TOOL_CALLS=24
RETRIEVAL_AGENT_MAX_CITATIONS=15
RETRIEVAL_AGENT_FALLBACK_TO_STANDARD=false
# 可选：若需要后端直连 MCP 核验或补读（默认消费 DSH SSE Tool Ledger）
WIKI_MCP_URL=
WIKI_MCP_TOKEN=
```

默认 `RETRIEVAL_EXECUTOR=standard` 保持原有单轮外部知识库直连检索路径，随时可无损切回。

多轮检索对同一片段保留最高观测搜索分数，正文补读不会覆盖它。搜索分数属于知识库查询结果，不是 Agent 对最终选用的置信度；确认页另行展示 Agent 的相关性判断和选用理由。

## 4. 离线自测

在仓库根目录执行：

```bash
node deploy/dsh-presets/casegen-retrieval-tool-restrict/selftest.mjs
node deploy/dsh-presets/casegen-retrieval-tool-restrict/scope-selftest.mjs
```

在 `backend/` 目录执行：

```bash
.venv/bin/python -m pytest -q tests/test_retrieval_agent.py tests/test_weknora_provider.py tests/test_agent_gateway.py tests/test_schema_migrations.py
```
