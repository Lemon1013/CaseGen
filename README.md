# CaseGen

面向金融 / 交易所等高准确度场景的 AI 测试场景与用例生成管理平台，**质量优先**。

核心主干：**需求分析 / 导入 → 外部知识库检索与确认 → 测试点规划与确认 → 逐点生成用例（功能 / NFR） → AI 评审与定向修订 → 场景管理 / 平台产物渲染**，同时提供基于本地 DSH 服务的 **AI Agent 多轮对话** 探索入口。

---

## 核心能力

- **场景生成流水线（主干）**：支持需求填写、文档导入（`.md` / `.txt` / `.pdf` / `.docx`）及需求优化；采用**检索快照确认 + 测试点确认**双人工检查点，支持逐点生成、前序场景摘要注入、测试点自检、Gap-fill 补漏、功能与非功能（NFR）策略模板、AI 评审、定向评审修订与单任务提示词优化，具备并发限流与重启状态恢复能力。
- **插件化外部知识库**：内嵌 Wiki 2.0 已下线，统一以项目级外部知识库作为知识源，内置熔断与凭据脱敏代理，支持以下 Provider：
  - `llm_wiki_django`：外部 LLM Wiki（支持匿名与 Django Session Cookie 登录、检索与正文读取）
  - `weknora`：腾讯 WeKnora 知识库（API Key 鉴权、混合检索与上下文片段查看）
  - `lexiang`：腾讯乐享知识库（OAuth2 鉴权、AI 搜索与原文档跳转）
- **AI Agent 对话与流水线增强（DSH 集成）**：对接本地 DSH 服务与 `.agents/skills/` 专家技能（`api-testing-expert`、`webapp-testing-expert`、`nfr-scenario-generator`），支持多轮对话生成用例并按消息归属直接入库；流水线的知识检索与 AI 评审也可按需切换为 DSH Agent 执行，管理员可在 **DSH 配置** 页在线维护连接参数。
- **多数据池与平台适配**：支持维护项目级数据池、测试平台与示例模板，将已入库的语义用例结合测试数据渲染为目标平台产物并管理导出。
- **账号认证与治理**：内置 Cookie Session + CSRF 校验、初始化管理员与注册开关、项目可见性隔离、提示词分级（引擎类归管理员，生成提示词支持 `system` / `shared` / `private` 及 Fork，严禁越权查看他人私有提示词与私有 Agent 会话），并提供管理员数据看板。

---

## 技术栈

| 层 | 技术 |
|----|------|
| 前端 | Vue 3.5 + TypeScript + Vite 8 + Element Plus 2.14 + Pinia 4 + Vue Router 5 + markdown-it |
| 后端 | Python 3.11+ + FastAPI + SQLModel + Uvicorn + httpx (`httpx[socks]`) + pypdf + python-docx + PyYAML |
| 存储 | SQLite（`data/meta/app.db`，由 `schema_migrations` 管理增量迁移）+ 本地上传原文目录（`data/raw/sources/`） |
| 模型与 Agent | 可配置的 OpenAI 兼容多模型网关（UI 配置）+ 可选本地 DSH Agent 服务与插件预设 |

---

## 环境要求

| 软件 | 版本要求 | 说明 |
|------|----------|------|
| **Python** | **3.11 或更高**（推荐 3.11 / 3.12） | 需支持 `python -m venv` 与 `pip` |
| **Node.js** | **18 或更高**（推荐 20 LTS / 22+） | 开发模式或重新构建前端时使用；生产单进程模式若已有 `frontend/dist/` 则运行期无需 Node.js |
| **Git** | 任意近期版本 | 克隆或管理源码 |
| 网络 | 可访问目标 LLM 网关（及外部知识库） | 无外部知识库时可使用内置 `mock_external_wiki` 进行联调 |

---

## 快速安装

### 1. 后端 Python 依赖

在**仓库根目录**执行：

```bash
cd backend
python -m venv .venv

# 激活虚拟环境
# Linux / macOS:
source .venv/bin/activate
# Windows Git Bash:
#   source .venv/Scripts/activate
# Windows PowerShell:
#   .\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
pip install -r requirements.txt
```

验证依赖：

```bash
python -c "import fastapi, sqlmodel, httpx, pypdf, docx, yaml; print('backend deps ok')"
```

### 2. 前端 Node 依赖

在**仓库根目录**执行：

```bash
cd frontend
npm install
```

### 3. 环境变量（可选）

后端配置直接从进程环境变量读取，默认可零配置启动；如需自定义，可参考 `backend/.env.example` 创建本地 `backend/.env`，启动 Uvicorn 时传入 `--env-file .env`。

常用环境变量（均对应 `backend/app/config.py` 默认值）：

| 分组 | 变量 | 含义 | 默认值 |
|------|------|------|--------|
| 基础与流水线 | `APP_DATA_DIR` | 运行时数据根目录（库、上传原文、默认 Agent 工作区） | 仓库根下 `data/` |
| 基础与流水线 | `LLM_DEFAULT_TIMEOUT_SEC` | 普通 LLM 请求超时（秒） | `180` |
| 基础与流水线 | `RETRIEVE_TOP_K` | 知识库默认检索条数 | `6` |
| 基础与流水线 | `MAX_CONTEXT_CHARS` | 生成阶段知识上下文字符上限 | `18000` |
| 基础与流水线 | `FINAL_SCORE_THRESHOLD` | AI 评审通过/终版评分门槛 | `80` |
| 基础与流水线 | `TASK_MAX_CONCURRENT` | 单进程最大并发流水线任务数 | `4` |
| 基础与流水线 | `ENABLE_TEST_POINT_SELF_CHECK` | 是否开启测试点自检补漏 | `false` |
| 基础与流水线 | `ENABLE_GENERATION_GAP_FILL` | 是否开启逐点生成后 Gap-fill 补漏 | `false` |
| 认证与安全 | `CASEGEN_AUTH_ENABLED` | 是否启用登录认证与 CSRF/Origin 校验 | `true` |
| 认证与安全 | `CASEGEN_ALLOW_REGISTRATION` | 是否允许自助注册（管理员也可在线切换） | `true` |
| 认证与安全 | `CASEGEN_CORS_ORIGINS` | 允许携带凭证的跨域源列表（逗号分隔，禁止 `*`） | `http://localhost:5173,http://127.0.0.1:5173` |
| DSH 与 Agent | `DSH_BASE_URL` | 本地 DSH 服务根地址（也可在前端「DSH 配置」页设置） | `http://127.0.0.1:31800/api/v1` |
| DSH 与 Agent | `DSH_API_TOKEN` | DSH Bearer Token（鉴权开启时填写） | 空 |
| DSH 与 Agent | `AGENT_ENABLED` | 是否启用 Agent 对话功能 | `true` |
| DSH 与 Agent | `AGENT_SKILLS_DIR` | 专家技能目录（扫描 `*/SKILL.md`） | `.agents/skills` |
| DSH 与 Agent | `RETRIEVAL_EXECUTOR` | 流水线检索执行器：`standard`（直连外部库）或 `dsh`（DSH 多轮检索） | `standard` |
| DSH 与 Agent | `REVIEW_EXECUTOR` | 流水线评审执行器：`llm`（直连模型）或 `dsh`（DSH 评审 Agent） | `llm` |

> **安全提示**：不要把模型 API Key 写进 `.env` 或提交任何 `.env`。模型密钥在前端 **模型配置** 页配置并存于本地 SQLite（`data/meta/app.db`）。

---

## 启动服务

### 方式 A：开发模式（前后端双进程）

**终端 1 — 后端（默认端口 `8000`）：**

```bash
cd backend
source .venv/bin/activate
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
# 如使用 backend/.env：
# uvicorn app.main:app --reload --env-file .env --host 0.0.0.0 --port 8000
```

- 健康检查：<http://127.0.0.1:8000/api/health> → `{"status":"ok"}`
- API 文档：<http://127.0.0.1:8000/docs>

**终端 2 — 前端（默认端口 `5173`）：**

```bash
cd frontend
npm run dev
```

浏览器访问 <http://127.0.0.1:5173>。Vite 已将 `/api` 代理至 `VITE_API_TARGET`（默认 `http://127.0.0.1:8000`）。

### 方式 B：Windows 一键开发启停脚本

在仓库根目录使用 PowerShell 执行：

```powershell
.\start.ps1   # 后台启动后端 (127.0.0.1:5050) 与前端 (127.0.0.1:5051)，日志写入 .run/
.\stop.ps1    # 停止由 start.ps1 启动的进程
```

### 方式 C：单进程生产模式（后端直接托管前端）

构建前端静态产物后，`backend/app/main.py` 会自动检测并挂载 `frontend/dist/`（含 SPA 路由回退），单进程即可同时提供前端页面与 `/api`：

```bash
cd frontend && npm run build
cd ../backend && uvicorn app.main:app --host 0.0.0.0 --port 8000
```

浏览器访问 <http://127.0.0.1:8000>。离线打包与跨环境部署脚手架见：

- Linux 离线部署与打包：[`deploy/linux/README.md`](deploy/linux/README.md)
- Windows 10 离线部署与快照：[`deploy/win10/README.md`](deploy/win10/README.md)

### （可选）启动本地 Mock 外部知识库

用于无真实外部知识库环境下的端到端联调（仅依赖 Python 标准库，零外部依赖）：

```bash
cd backend
# 匿名模式
python mock_external_wiki/server.py --port 8020 --host 127.0.0.1
# Django Session Cookie 鉴权模式（默认账号 admin / admin123）
python mock_external_wiki/server.py --port 8020 --require-auth
```

详细协议与端点说明见 [`backend/mock_external_wiki/README.md`](backend/mock_external_wiki/README.md)。

---

## 首次使用引导

1. **初始化管理员**：首次访问页面会自动跳转至 **初始化管理员**（`/setup`），创建管理员账号并登录。
2. **配置模型网关**：进入 **模型配置**（`/models`），新增 OpenAI 兼容模型（填写名称、`base_url`、`model`、`api_key`）并设为默认。
3. **配置项目与外部知识库**：进入 **项目管理**（`/spaces`），创建或选择项目，绑定一个或多个外部知识库（`llm_wiki_django` / `weknora` / `lexiang`，或连接本地 `mock_external_wiki`）。若暂未配置外部知识库，流水线也支持在提示后由人工确认继续生成。
4. **（可选）配置 DSH**：如需使用 **Agent 对话** 或 DSH 检索/评审能力，在 **DSH 配置**（`/dsh-settings`）填写本地 DSH 地址并测试连通性；DSH 插件预设位于 `deploy/dsh-presets/`。
5. **开始生成场景**：
   - 进入 **场景生成**（`/tasks`）新建任务，填写需求或导入需求文档（样例文档参考 [`fixtures/sample_balance_rules.md`](fixtures/sample_balance_rules.md)），按提示依次完成检索快照确认、测试点确认、逐点用例生成与 AI 评审，最后入库至 **场景管理**（`/cases`）。
   - 或进入 **Agent 对话**（`/agent`），选择专家技能开展多轮对话，并将生成的用例弹窗归属后直接入库。

---

## 目录结构

```text
CaseGen/
├── backend/
│   ├── app/
│   │   ├── api/                      # REST 路由（auth / tasks / cases / projects / knowledge_sources / agent_chat / dsh_settings / platform_data / dashboard 等）
│   │   ├── default_prompts/          # 内置提示词（generate / generate_nfr / test_points / review / optimize / requirement_optimize / 平台渲染等）
│   │   ├── models/                   # SQLModel 数据库实体
│   │   ├── schemas/                  # Pydantic 请求与响应模型
│   │   ├── services/
│   │   │   ├── pipeline/             # 模块化场景生成流水线（retrieval / context / test_points / generation / review / revise / orchestrator）
│   │   │   ├── knowledge_providers/  # 多外部知识库插件（llm_wiki_django / weknora / lexiang / registry / circuit）
│   │   │   └── ...                   # Agent 网关与流式广播、任务并发调度、权限与项目管理、平台数据、看板聚合等
│   │   ├── config.py
│   │   ├── db.py                     # SQLite 初始化与 schema_migrations 增量迁移
│   │   └── main.py                   # FastAPI 入口、认证/作用域中间件与单进程静态前端托管
│   ├── mock_external_wiki/           # 标准库实现的本地 Mock 外部知识库服务
│   ├── scripts/                      # 运维与端到端辅助脚本
│   ├── tests/                        # pytest 后端单元测试与集成测试
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── api/                      # 后端 API 封装与全局拦截器
│   │   ├── components/               # 通用组件、任务详情拆分子组件（task/）、Agent 对话组件（agent/）、看板组件（dashboard/）
│   │   ├── composables/              # SSE 流式订阅、任务动作、草稿同步等复用逻辑
│   │   ├── layouts/                  # MainLayout（侧边栏 3 组导航与项目切换）
│   │   ├── router/                   # 路由与认证/管理员守卫
│   │   ├── stores/                   # Pinia Store（agentChatStore 等）
│   │   └── views/                    # 页面视图（场景生成/详情、Agent 对话、场景管理、项目管理、提示词、模型、DSH 配置、平台适配、看板等）
│   └── package.json
├── .agents/skills/                   # Agent 专家技能定义（api-testing-expert / webapp-testing-expert / nfr-scenario-generator）
├── deploy/                           # Linux / Win10 离线打包部署脚手架与 DSH 插件预设（dsh-presets/）
├── tools/                            # 运行时覆盖率验证（runtime_validation/）与多模型评测基准（scenario_benchmark/）
├── fixtures/                         # 演示规则样例与检索评测数据
├── docs/                             # 设计规格、重构决策、流程详解、评测台账与外部接口参考
├── data/                             # 运行时数据目录（Git 忽略，首次启动自动创建）
│   ├── meta/app.db                   # SQLite 数据库（含模型密钥、账号、任务、用例、外部库配置）
│   ├── raw/sources/                  # 上传原文存储
│   └── agent-workspace/              # 默认 Agent 工作目录
├── start.ps1 / stop.ps1              # Windows PowerShell 一键开发启停脚本
└── AGENTS.md                         # 仓库开发规范与测试约定
```

---

## 测试与构建验证

### 后端测试

```bash
cd backend
source .venv/bin/activate
pytest -q
```

> 若当前 shell 配置了包含 IPv6 CIDR 的 `NO_PROXY`（或全局代理环境变量），可能导致 `tests/test_mock_external_wiki.py` 中的 `httpx` 解析异常；跑全量测试前可先临时清理代理变量：
>
> ```bash
> env -u NO_PROXY -u no_proxy -u ALL_PROXY -u all_proxy -u HTTP_PROXY -u http_proxy -u HTTPS_PROXY -u https_proxy pytest -q
> ```

### 前端类型检查与生产构建

```bash
cd frontend
npm run build
```

---

## 迁移与数据备份注意

| 需携带 | 无需携带（目标机重装/重建） |
|--------|-----------------------------|
| Git 源码（或通过 `deploy/` 生成的发布包） | `backend/.venv/` |
| 可选：`data/meta/app.db` 与 `data/raw/sources/`（保留历史任务、用例与配置；**库内含明文模型 API Key**） | `frontend/node_modules/` |
| 可选：`backend/.env` | `__pycache__`、`.pytest_cache`、`.run/` |

- `data/` 已在 `.gitignore` 中，默认不纳入 Git。
- 升级或变更数据库前请先备份 `data/meta/app.db`；旧版内嵌 Wiki 数据表在迁移策略下仅停止读写、不执行 `DROP TABLE`，以保证老库兼容与零丢失。

---

## 常见问题

**Q: 首次访问跳转到 `/setup`？**  
认证默认开启（`CASEGEN_AUTH_ENABLED=true`），首次部署需创建一个本地管理员账号。如仅用于受控内网临时免登演示，可将 `CASEGEN_AUTH_ENABLED=false` 后重启后端。

**Q: 更换前端访问地址/端口后写接口返回 `403 Cross-origin request blocked`？**  
启用认证时会校验 `Origin` / `Referer`。请将实际访问的前端源添加到环境变量 `CASEGEN_CORS_ORIGINS`（逗号分隔）并重启后端，或使用单进程生产模式同源访问。

**Q: 项目没有外部知识库可以体验生成流程吗？**  
可以。既可启动内置 `backend/mock_external_wiki/server.py` 并在 **项目管理** 中添加为 `llm_wiki_django` 源，也可在无知识库情况下按界面提示人工确认后继续生成。

**Q: `python` 版本低于 3.11？**  
请安装 Python 3.11+（Windows 可用 `py -3.11 -m venv .venv` 指定解释器）。

---

## 相关文档

- **重构决策与实施计划**：[`docs/superpowers/specs/2026-11-20-casegen-refactor-decisions.md`](docs/superpowers/specs/2026-11-20-casegen-refactor-decisions.md)、[`docs/superpowers/plans/2026-11-20-casegen-refactor-plan.md`](docs/superpowers/plans/2026-11-20-casegen-refactor-plan.md)
- **场景生成与多轮修订**：[`docs/场景生成流程详解.md`](docs/场景生成流程详解.md)、[`docs/superpowers/specs/2026-12-08-pipeline-multipass-and-targeted-revision-design.md`](docs/superpowers/specs/2026-12-08-pipeline-multipass-and-targeted-revision-design.md)
- **DSH Agent 集成设计**：[`docs/superpowers/specs/2026-11-04-dsh-agent-integration-design.md`](docs/superpowers/specs/2026-11-04-dsh-agent-integration-design.md)、[`docs/superpowers/specs/2026-11-25-dsh-retrieval-agent-design.md`](docs/superpowers/specs/2026-11-25-dsh-retrieval-agent-design.md)、[`docs/superpowers/specs/2026-11-23-dsh-review-agent-design.md`](docs/superpowers/specs/2026-11-23-dsh-review-agent-design.md)
- **多数据池与平台适配**：[`docs/superpowers/specs/2026-08-26-multi-data-pool-example-driven-platform-design.md`](docs/superpowers/specs/2026-08-26-multi-data-pool-example-driven-platform-design.md)
- **外部知识库协议与 Mock**：[`docs/llm-wiki-reference/API_README.md`](docs/llm-wiki-reference/API_README.md)、[`backend/mock_external_wiki/README.md`](backend/mock_external_wiki/README.md)
- **评测与验证工具**：[`docs/全场景评测操作说明.md`](docs/全场景评测操作说明.md)、[`docs/评测台账.md`](docs/评测台账.md)、[`tools/runtime_validation/README.md`](tools/runtime_validation/README.md)、[`tools/scenario_benchmark/README.md`](tools/scenario_benchmark/README.md)
- **离线部署手册**：[`deploy/linux/README.md`](deploy/linux/README.md)、[`deploy/win10/README.md`](deploy/win10/README.md)

## 仓库

- SSH：`git@github.com:Lemon1013/CaseGen.git`
- HTTPS：`https://github.com/Lemon1013/CaseGen.git`
