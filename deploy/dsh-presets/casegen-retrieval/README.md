# CaseGen 知识检索 Agent 部署

本 bundle 提供 `casegen-retrieval` preset 与它的只读 MCP 工具守卫，用于替换或升级 CaseGen 任务流水线中的外部知识库单轮检索阶段，支持多轮需求拆解、章节原文补读和跨模块去噪，并输出 `retrieval-result.v1` 结构化 JSON。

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

守卫 `retrieval-tool-restrict.mjs` 随本包发布，仅约束 `casegen-retrieval` preset，不影响其他 preset：
- 仅放行 `mcp__casegen_wiki__wiki_search` 与 `mcp__casegen_wiki__wiki_read_evidence`。
- 显式屏蔽 `mcp__casegen_wiki__wiki_list_projects`、本地文件读写、shell、代码执行、子代理及所有其他 MCP 工具。
- 校验 `projectId`（UUID）、`query`、`chunkId` 参数合法性，并强制工具调用次数上限（默认 24）。

DSH Electron 管理的 `desktop` profile 应使用 Electron 提供的插件管理 / Skill & MCP 面板入口，不要直接破坏性改写 profile 受管文件。

## 3. 配置 CaseGen 后端

在 CaseGen 后端 `.env` 中配置并重启后端：

```dotenv
RETRIEVAL_EXECUTOR=dsh
RETRIEVAL_AGENT_PRESET=casegen-retrieval
RETRIEVAL_AGENT_MODEL=
RETRIEVAL_AGENT_TIMEOUT_SEC=300
RETRIEVAL_AGENT_MAX_TOOL_CALLS=12
RETRIEVAL_AGENT_MAX_CITATIONS=15
RETRIEVAL_AGENT_FALLBACK_TO_STANDARD=false
# 可选：若需要后端直连 MCP 核验或补读（默认消费 DSH SSE Tool Ledger）
WIKI_MCP_URL=
WIKI_MCP_TOKEN=
```

默认 `RETRIEVAL_EXECUTOR=standard` 保持原有单轮外部知识库直连检索路径，随时可无损切回。

## 4. 离线自测

在仓库根目录执行：

```bash
node deploy/dsh-presets/casegen-retrieval-tool-restrict/selftest.mjs
```

在 `backend/` 目录执行：

```bash
.venv/bin/python -m pytest -q tests/test_retrieval_agent.py tests/test_agent_gateway.py tests/test_schema_migrations.py
```
