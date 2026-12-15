# CaseGen DSH 插件独立包说明

本目录为 **CaseGen 专用 DSH 插件独立分发目录**，包含全部预设、工具守卫、内置专家技能和离线 `.tgz` 归档，已移除开发机绝对路径依赖，可随 CaseGen 部署或单独拷贝到 DSH 节点安装。

## 目录结构

```
dsh-plugins/
├── casegen-testcase/              # 对话生成用例预设包 (@local/dsh-casegen-testcase-preset)
│   ├── package.json
│   ├── cordis.patch.yml           # 自包含配置：引用自身工具守卫、对话 MCP 范围守卫与内嵌 skills/
│   ├── casegen-tool-restrict*.mjs # 工具白名单守卫
│   ├── chat-scope.mjs             # 对话模式项目级外部知识库 MCP 范围守卫
│   └── skills/                    # 随包打包的专家技能 (api-testing-expert / webapp-testing-expert)
├── casegen-review/                # 流水线评审预设包 (@local/dsh-casegen-review-preset)
│   ├── package.json
│   ├── cordis.patch.yml
│   ├── review-tool-restrict.mjs   # 评审只读路径守卫
│   └── README.md
├── casegen-tool-restrict/         # 独立工具守卫包及离线自测 (selftest.mjs)
├── casegen-review-tool-restrict/  # 评审守卫离线自测 (selftest.mjs)
├── casegen-retrieval/             # 检索预设、工具白名单与每任务知识库范围守卫
├── casegen-retrieval-tool-restrict/ # 检索与范围守卫离线自测
├── dist/                          # npm pack 离线归档 (.tgz)
│   ├── local-dsh-casegen-testcase-preset-1.1.0.tgz
│   ├── local-dsh-casegen-review-preset-1.0.0.tgz
│   ├── local-dsh-casegen-retrieval-preset-1.1.0.tgz
│   └── local-dsh-casegen-tool-restrict-1.1.0.tgz
├── install-dsh-plugins.sh         # CLI 一键安装脚本
└── README.md
```

## 安装方式

### 方式一：DSH CLI / Web / 自定义 Profile（推荐用于 Linux 服务器）

执行一键安装脚本（默认安装 `.tgz` 归档，并自动执行离线守卫自测）：

```bash
./dsh-plugins/install-dsh-plugins.sh --profile web
```

若需要新建专用 profile（基于 `web` 模板）：

```bash
./dsh-plugins/install-dsh-plugins.sh --profile casegen --from-default web
```

> 请确保该 profile 同时安装并启用了 `dsh-web-service`（监听 `127.0.0.1:31800`）。

### 方式二：DSH Electron (`desktop` profile)

DSH CLI 禁止直接修改 `desktop` profile。请在 DSH Electron 的**插件管理**页面安装本地包，或在具备 `plugin_manager` 的会话中执行 `action=install_bundle`，依次安装以下三个包（`.tgz` 或目录均可）：

1. `.../dsh-plugins/dist/local-dsh-casegen-testcase-preset-1.1.0.tgz`（或 `.../dsh-plugins/casegen-testcase`）
2. `.../dsh-plugins/dist/local-dsh-casegen-review-preset-1.0.0.tgz`（或 `.../dsh-plugins/casegen-review`）
3. `.../dsh-plugins/dist/local-dsh-casegen-retrieval-preset-1.1.0.tgz`（或 `.../dsh-plugins/casegen-retrieval`）

## 验证安装

1. 离线守卫自测：
   ```bash
   node dsh-plugins/casegen-tool-restrict/selftest.mjs
   node dsh-plugins/casegen-review-tool-restrict/selftest.mjs
   node dsh-plugins/casegen-retrieval-tool-restrict/selftest.mjs
   node dsh-plugins/casegen-retrieval-tool-restrict/scope-selftest.mjs
   ```
2. 存活与预设检查（启动 DSH + `dsh-web-service` 后）：
   ```bash
   curl -s http://127.0.0.1:31800/api/v1/presets
   ```
   响应中应能看到 `casegen-testcase`、`casegen-review` 与 `casegen-retrieval`。

## CaseGen 后端启用配置

在 `backend/.env`（或进程环境变量）中配置：

```dotenv
DSH_BASE_URL=http://127.0.0.1:31800/api/v1
AGENT_ENABLED=true
AGENT_PRESET=casegen-testcase
REVIEW_EXECUTOR=dsh
REVIEW_AGENT_PRESET=casegen-review
RETRIEVAL_EXECUTOR=dsh
RETRIEVAL_AGENT_PRESET=casegen-retrieval
RETRIEVAL_AGENT_MAX_TOOL_CALLS=24
```

重启 CaseGen 后端即可生效。

检索 preset 与对话 preset（`casegen-testcase` 1.1.0）安装后，还需在同一 DSH profile 配置 WeKnora/Django MCP，服务名应与 CaseGen 知识源的 `mcp_server_name` 一致。CaseGen 为每次检索任务创建 `.casegen-retrieval-scope.json`，并在每轮 Agent 对话前原子同步 `.casegen-chat-scope.json`；守卫只允许访问该项目绑定的知识库。CaseGen 与 DSH 需共享工作目录的绝对路径，异机部署不能仅修改服务地址后直接使用。
