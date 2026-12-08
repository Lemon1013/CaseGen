# Repository Guidelines

## 项目结构与模块划分

CaseGen 是 Vue 3 + FastAPI 的单仓应用（内嵌 Wiki 2.0 已下线，统一采用外部知识库 + 模块化生成流水线 + DSH Agent 架构）。

- **后端 (`backend/app/`)**：`api/` 放 REST 路由，`services/pipeline/` 放模块化场景生成流水线（`retrieval` / `context` / `test_points` / `generation` / `review` / `revise` / `orchestrator`），`services/knowledge_providers/` 放插件化外部知识库适配（`llm_wiki_django`、`weknora`、`lexiang` 及熔断），其余 `services/` 放 LLM 封装、DSH Agent 网关、SSE 广播、并发调度、权限与看板逻辑；`models/` 与 `schemas/` 分别放 SQLModel 实体和接口结构，`default_prompts/` 保存内置提示词。后端测试位于 `backend/tests/`，本地联调用的零依赖 Mock 外部知识库在 `backend/mock_external_wiki/`。
- **前端 (`frontend/src/`)**：按 `views/`、`components/`（含 `task/`、`agent/`、`dashboard/`、`common/`）、`composables/`、`stores/`、`api/`、`router/`、`layouts/` 和 `utils/` 划分；静态资源位于 `src/assets/` 或 `public/`。存在 `frontend/dist/` 时，`backend/app/main.py` 支持单进程直接托管前端。
- **其他目录**：`.agents/skills/` 放 Agent 专家技能，`deploy/` 放 Linux/Win10 离线打包脚手架与 DSH 插件预设（`dsh-presets/`），`fixtures/` 提供演示文档与检索样本，`docs/superpowers/` 保存设计规格与实施计划，`tools/` 放覆盖率验证与模型评测脚本。`data/` 是运行时目录（`meta/app.db`、`raw/sources/`、默认 `agent-workspace/`），不纳入版本控制。

## 架构边界与约束

- **多数据池与平台适配（模块 1）冻结**：无明确需求不修改 `api/platform_data.py`、`schemas/platform_data.py`、`api/platformData.ts` 及 5 个平台前端页面（`DataPoolsView` / `Platform*View`）业务逻辑；改动公共底座时须保持 `Project.default_wiki_space_id`、`TestCase` 读取、`ModelConfig` 以及 `data_description_parse` / `platform_example_render` 提示词兼容。
- **数据零丢失**：数据库结构变更统一通过 `backend/app/db.py` 的 `schema_migrations` 增量迁移；历史内嵌 Wiki 表仅停止读写，严禁 `DROP TABLE`。
- **隐私隔离**：普通用户的 `private` 生成提示词与他人 Agent 会话属于私有数据，管理员亦不可越权查看。
- **外围评测工具**：非专项任务不改动 `tools/` 下的脚本。

## 构建、测试与开发命令

后端要求 Python 3.11+。在 `backend/` 中执行：

```bash
python -m venv .venv
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
pytest -q
```

可用 `pytest tests/test_pipeline_phase3.py -q` 或 `pytest tests/test_knowledge_providers.py -q` 运行单个测试文件。若当前 shell 的 `NO_PROXY` 包含 IPv6 CIDR（导致 `test_mock_external_wiki.py` 中 `httpx` 解析报错），跑全量测试前先清理代理环境变量：

```bash
env -u NO_PROXY -u no_proxy -u ALL_PROXY -u all_proxy -u HTTP_PROXY -u http_proxy -u HTTPS_PROXY -u https_proxy pytest -q
```

前端要求 Node.js 18+，在 `frontend/` 中执行：

```bash
npm install
npm run dev       # Vite 开发服务器，/api 代理到 VITE_API_TARGET（默认 8000 端口）
npm run build     # vue-tsc -b 类型检查并生成生产构建
npm run preview   # 本地预览构建结果
```

## 编码风格与命名规范

Python 使用四空格缩进、类型注解和 `snake_case`；类使用 `PascalCase`。路由应保持精简，检索、生成、评审、权限判断和状态流转放入服务层。Vue 使用 `<script setup lang="ts">`、两空格缩进和无分号风格；组件文件采用 `PascalCase.vue`，变量与函数采用 `camelCase`。前后端 API 字段保持现有 `snake_case`。项目暂未配置 Ruff、Black、ESLint 或 Prettier，修改时应遵循相邻代码格式。

## 测试要求

后端使用 `pytest` 与 `pytest-asyncio`，测试文件命名为 `test_<功能>.py`，测试函数命名为 `test_<行为>`。新增路由或服务时，应覆盖正常路径、校验错误、失败重试、权限边界和状态转换。使用 `tmp_app_data` 隔离 SQLite、上传原文与 Agent 工作区（该 fixture 默认关闭 `AUTH_ENABLED`，鉴权相关测试须显式重新开启），并模拟 `httpx` / LLM / DSH 调用；单元测试不得访问真实模型或外部服务。前端尚无自动化测试脚本，提交前至少运行 `npm run build`。

## 提交与合并请求

提交历史采用 Conventional Commits，如 `feat:`、`fix:`、`refactor:`、`docs:`、`chore:`、`build:`；使用简短、祈使式标题，例如 `feat: add weknora knowledge provider`、`fix: guard stopped task in pipeline retry`。每个提交只处理一个主题，勿混入 `.claude/`、`.codex/`、本地日志或临时打包产物。合并请求应说明用户可见行为、关联 Issue 或计划任务、列出验证命令；UI 变更附截图，接口或数据库变化附迁移说明。

## 配置与安全

从 `backend/.env.example` 创建本地 `.env`，不要提交任何真实 `.env` 或密钥。模型 API Key 与外部知识库凭据存于本地 SQLite（`data/meta/app.db`），`data/` 备份包含敏感信息。不要提交 `.venv/`、`node_modules/`、`frontend/dist/`、`.run/`、数据库、离线发布压缩包（`CaseGen-*.zip` / `*.tar.gz`）或客户上传文档。
