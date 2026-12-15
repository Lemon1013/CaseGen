# CaseGen Linux 部署与打包说明

本目录提供 CaseGen 在 Linux（默认离线环境）的打包、安装、启停脚手架，随 `.tar.gz` 发布包一并交付。

## 发布包目录结构

```
CaseGen/
├── backend/                     # FastAPI 后端源码
│   ├── app/
│   ├── mock_external_wiki/      # 可选外部知识库 mock 服务（标准库零依赖）
│   └── requirements.txt
├── frontend/
│   ├── dist/                    # 前端生产构建（单进程托管，运行期无需 Node.js）
│   └── src/                     # 前端源码
├── .agents/skills/              # CaseGen 后端扫描的专家技能目录
├── dsh-plugins/                 # 【独立目录】DSH 插件包、自测脚本、.tgz 归档与安装脚本
│   ├── casegen-testcase/
│   ├── casegen-review/
│   ├── casegen-retrieval/
│   ├── casegen-tool-restrict/
│   ├── casegen-review-tool-restrict/
│   ├── casegen-retrieval-tool-restrict/
│   ├── dist/*.tgz
│   ├── install-dsh-plugins.sh
│   └── README.md
└── deploy/linux/
    ├── install.sh               # ① 创建 venv 并安装后端依赖（默认离线 wheels）
    ├── start.sh                 # ② 启动单进程服务（后端 8000 + 前端页面）
    ├── stop.sh                  # ③ 停止服务
    ├── package.sh               # 本地打 Linux .tar.gz 包
    ├── requirements-offline.txt # 锁定版本的离线依赖清单
    ├── backend_wheels/          # Linux x86_64 / Python 3.12 离线 wheels
    └── README.md
```

## 目标机部署步骤

### 1. 解压发布包

```bash
tar -xzf CaseGen-linux-*.tar.gz
cd CaseGen
```

### 2. 安装后端依赖

目标机需具备 **Python 3.11+**（含 `python3-venv`）；若离线安装随包 `backend_wheels/`，推荐使用 **Linux x86_64 + Python 3.12**：

```bash
./deploy/linux/install.sh
```

若目标机 Python 版本不是 3.12 或为其他架构且具备网络，可改用在线安装：

```bash
./deploy/linux/install.sh --online
```

### 3. （可选）配置环境变量

如需开启 DSH 预设或自定义数据目录，可从模板创建 `backend/.env`：

```bash
cp backend/.env.example backend/.env
```

`start.sh` 会自动读取 `backend/.env`（不覆盖外部已导出的环境变量）。

### 4. 启动与停止服务

```bash
./deploy/linux/start.sh          # 后台启动，默认监听 0.0.0.0:8000
./deploy/linux/stop.sh           # 停止服务
```

也支持前台模式（适合 systemd / Docker）：

```bash
./deploy/linux/start.sh --foreground --port 8000
```

浏览器访问 **http://127.0.0.1:8000**（健康检查 `/api/health`）。

## DSH 插件部署

DSH 插件已单独整理在包顶层的 `dsh-plugins/` 独立目录中，详见 `dsh-plugins/README.md`。

快速安装命令（CLI 管理的 profile，如 `web`）：

```bash
./dsh-plugins/install-dsh-plugins.sh --profile web
```

如使用 DSH Electron（`desktop` profile），请在 Electron 插件管理中安装生成、评审和检索三个 preset 的 `.tgz` 包（或对应的解压目录）。

启用 Agent 检索还需设置 `RETRIEVAL_EXECUTOR=dsh`、`RETRIEVAL_AGENT_PRESET=casegen-retrieval`、`RETRIEVAL_AGENT_MAX_TOOL_CALLS=24`，并在同一个 DSH profile 配置知识库 MCP。WeKnora 源可通过 `mcp_server_name` 匹配注册的 MCP 服务名；每次任务会注入当前项目绑定的知识库 ID。范围守卫要求 CaseGen 与 DSH 共享同一绝对路径的工作目录，不支持仅能通过网络访问、工作区路径不共享的部署方式。

## 本地重新打包

在仓库根目录执行：

```bash
./deploy/linux/package.sh
```

脚本会自动：
1. 构建前端 `frontend/dist/`（可通过 `--skip-frontend-build` 跳过）；
2. 准备 `deploy/linux/backend_wheels/`（仅缺失时下载，可通过 `--refresh-wheels` 强制刷新）；
3. 组装自包含 `dsh-plugins/` 独立目录及 `.tgz` 归档，并运行全部 DSH 守卫自测；
4. 排除 `.git/`、`data/`、`backend/.env`、`.venv/`、`node_modules/`、Win10 wheels 等内容，生成 `CaseGen-linux-YYYYMMDD-HHMMSS.tar.gz` 与 `.sha256` 并执行打包校验。
