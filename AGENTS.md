# Repository Guidelines

## 1. 项目坐标

- **项目是什么**：CaseGen —— 面向金融/交易所等高严谨业务场景、质量优先的 AI 测试用例生成与管理平台（涵盖版本交付、需求管理、1:N 外部知识库检索、双人工检查点逐点流式生成、AI 独立评审、DSH Agent 多轮对话、用例库管理及多平台用例适配）。
- **技术栈**：
  - 前端：Vue 3.5 + TypeScript + Vite 8 + Vue Router 5 + Pinia 4 + Element Plus + `markdown-it` + `json5`
  - 后端：Python 3.11+ + FastAPI + SQLModel + SQLite（`data/meta/app.db`）+ `httpx` + `pypdf` + `python-docx`
  - 测试：`pytest` + `pytest-asyncio`
- **包管理器**：
  - 后端：`pip`（虚拟环境 `backend/.venv`，依赖清单 `backend/requirements.txt`；注意当前代码需兼容 `sqlmodel<0.0.30`）
  - 前端：`npm`（Node.js 18+，锁文件 `frontend/package-lock.json`）
- **仓库结构**：
  - `docs/` —— 需求、设计规格、实施计划、评测说明与验收文档的唯一存放地
  - `backend/app/` —— 后端生产代码（`api/`、`services/`、`models/`、`schemas/`、`default_prompts/`）
  - `backend/tests/` —— 后端自动化测试代码，目录与测试命名（`test_<功能>.py`）与后端生产模块对齐
  - `frontend/src/` —— 前端生产代码（`views/`、`components/`、`api/`、`router/`、`layouts/`、`stores/`、`composables/`、`utils/`）
  - `deploy/` —— Win10 离线部署脚本与 DSH Agent 预设插件
  - `tools/` —— 独立评测与运行验收脚本（保持独立）
  - `fixtures/` —— 演示样例文档；`data/` —— 运行时 SQLite 与上传文件（不纳入版本控制）
- **本机启动**：
  - 一键脚本（Windows PowerShell，前端 `http://127.0.0.1:5051`、后端 `http://127.0.0.1:5050`）：仓库根目录执行 `.\start.ps1` 启动、`.\stop.ps1` 停止
  - 手动双进程开发模式：
    - 后端：`cd backend && .\.venv\Scripts\Activate.ps1 && uvicorn app.main:app --reload --host 0.0.0.0 --port 8000`
    - 前端：`cd frontend && npm run dev`（默认 `http://127.0.0.1:5173`，`/api` 代理至 `8000`）

## 项目结构与模块划分

CaseGen 是 Vue 3 + FastAPI 的单仓应用。`backend/app/api/` 放 REST 路由，`services/` 放 Wiki 摄入、混合检索、LLM 和任务流水线，`models/` 与 `schemas/` 分别放 SQLModel 实体和接口结构，`default_prompts/` 保存内置提示词。后端测试位于 `backend/tests/`。前端代码在 `frontend/src/`，按 `views/`、`components/`、`api/`、`router/` 和 `layouts/` 划分；静态资源位于 `src/assets/` 或 `public/`。`fixtures/` 提供演示文档，`docs/superpowers/` 保存设计规格与实施计划。`data/` 是运行时上传文件、Markdown Wiki 和 SQLite 数据，不纳入版本控制。

## 构建、测试与开发命令

后端要求 Python 3.11+。在 `backend/` 中执行：

```bash
python -m venv .venv
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
pytest -q
```

可用 `pytest tests/test_retrieve.py -q` 运行单个测试文件。前端要求 Node.js 18+，在 `frontend/` 中执行：

```bash
npm install
npm run dev       # Vite 开发服务器，/api 代理到 8000 端口
npm run build     # vue-tsc 类型检查并生成生产构建
npm run preview   # 本地预览构建结果
```

## 编码风格与命名规范

Python 使用四空格缩进、类型注解和 `snake_case`；类使用 `PascalCase`。路由应保持精简，解析、检索和状态流转放入服务层。Vue 使用 `<script setup lang="ts">`、两空格缩进和无分号风格；组件文件采用 `PascalCase.vue`，变量与函数采用 `camelCase`。前后端 API 字段保持现有 `snake_case`。项目暂未配置 Ruff、Black、ESLint 或 Prettier，修改时应遵循相邻代码格式。

## 测试要求

后端使用 `pytest` 与 `pytest-asyncio`，测试文件命名为 `test_<功能>.py`，测试函数命名为 `test_<行为>`。新增路由或服务时，应覆盖正常路径、校验错误、失败重试和状态转换。使用 `tmp_app_data` 隔离 SQLite、Wiki 和上传目录，并模拟 `httpx`/LLM 调用；单元测试不得访问真实模型。前端尚无自动化测试脚本，提交前至少运行 `npm run build`。

## 提交与合并请求

提交历史主要采用 Conventional Commits，如 `docs:`、`chore:`；继续使用简短、祈使式标题，例如 `feat: add hybrid wiki retrieval`、`fix: handle ingest timeout`。每个提交只处理一个主题。合并请求应说明用户可见行为、关联 Issue 或计划任务、列出验证命令；UI 变更附截图，接口或配置变化附迁移说明。

## 配置与安全

从 `backend/.env.example` 创建本地 `.env`，不要提交密钥。模型 API Key 存于本地 SQLite，`data/` 备份可能包含敏感信息。不要提交 `.venv/`、`node_modules/`、`frontend/dist/`、数据库或客户上传文档。

## 不可违背的铁律（Hard Rules）

- **需求先行**：任何功能改动必须能追溯到一条需求编号（见第 4 节）。没有编号的需求，先建编号再写代码。
- **文档同 Commit**：代码与 `docs/` 下的需求文档、用户说明、使用说明、测试用例必须在同一次提交中更新，不允许「代码先合、文档后补」。
- **测试不减**：任何一次变更都不允许降低原有测试通过率。改坏了旧用例，要么修代码，要么走需求变更流程显式声明行为变更（见第 6 节）。
- **最小 Diff**：不得借修 Bug 之名重构周边历史代码；不得顺手格式化无关文件。
- **禁止项**：
  - 严禁修改数据库历史迁移文件，结构变更一律新增迁移；
  - 严禁在代码、文档、用例中写入密钥、Token、内网地址、真实用户数据；
  - 严禁自动执行 `git push`、发布、删除分支等对外不可逆操作。
- **权限分层**：
  - ✅ 可自主执行：读文件、检索、跑测试、跑 lint、格式化、写文档与用例；
  - ❓ 需求有歧义时先提问，不猜。

## 沟通与输出约定

- 全程用简体中文回复，代码标识符、命令、日志保持英文原文。
- 回复先给结论与改动清单（改了哪些文件、对应哪个需求编号、跑了哪些用例），再给细节。
- 遇到不确定的需求：列出你的理解 + 最多 3 个候选方案，让我选，不要自行拍板。
- 发现自己此前写错的文档或用例，主动指出并修正，不静默略过。
