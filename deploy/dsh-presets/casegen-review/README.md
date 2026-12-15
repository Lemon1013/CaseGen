# CaseGen 评审 Agent 部署

本 bundle 提供 `casegen-review` preset 和它的只读工具守卫。适用于传统流水线的手动评审与生成后自动评审，结果使用现有六字段 JSON。知识库 MCP 不是依赖。

## 安装到 DSH

通过目标 DSH 的插件管理安装本目录对应的 bundle，启用后检查 `GET <DSH_BASE_URL>/presets` 中包含 `casegen-review`。安装目标必须是 DSH 所在机器上的目录；也可以在具有对应文件的部署包中安装。

如使用提供 `plugin_manager` 的 DSH 管理入口，操作为 `action=install_bundle`，`target` 填本目录的绝对路径。插件管理界面也可以安装同一个本地 bundle。

守卫代码随 preset 包发布，通过 `@local/dsh-casegen-review-preset/review-tool-restrict.mjs` 加载，无需另外安装守卫包。守卫仅约束 `casegen-review`，不会改变其他 preset。

DSH Electron 管理的 `desktop` profile 需要使用 Electron 的插件管理入口。命令行若提示该 profile 由 Electron 专属管理，应在该入口安装，不能直接改写 profile 文件绕过管理机制。

## 配置 CaseGen

在后端实际使用的环境配置中设置，随后重启 CaseGen 后端以加载配置：

```dotenv
REVIEW_EXECUTOR=dsh
REVIEW_AGENT_PRESET=casegen-review
REVIEW_AGENT_MODEL=
REVIEW_AGENT_TIMEOUT_SEC=1200
```

同时沿用 `DSH_BASE_URL`、可选 `DSH_API_TOKEN`、`AGENT_ENABLED=true` 及现有工作目录和并发配置。

`REVIEW_AGENT_MODEL` 非空时必须填写 DSH 模型目录里的 `provider/model`。留空时，每次执行会解析并保存当时的 DSH 默认模型，包括其 `reasoningEffort`；推理强度会按模型目录校验、传入会话并回读核对，避免丢失已有推理配置。不会使用平台 `ModelConfig` 的数据库 ID 或显示名称替代它，也不会静默回退模型。

首版使用现有同机文件系统拓扑：CaseGen 可创建 DSH 能访问的 `AGENT_WORKSPACE_ROOT/reviews/<run_id>`。材料仍通过 HTTP 文件上传传递。异机或容器部署应先完成两端工作区路径适配，不能仅修改服务地址后假定本地目录也在远端存在。

数据库启动迁移新增内部 `task_review_runs` 表和活动执行唯一索引，已有评审字段、历史记录和前端展示不变。默认 `REVIEW_EXECUTOR=llm`，切回 `llm` 即恢复原模型评审路径；历史 Agent 报告继续可读。

## 验证部署

1. 检查目标节点的模型目录和 `casegen-review` preset 可用。
2. 在当前任务页面发起一次评审，确认任务进入 `reviewing`，完成后进入 `reviewed`。
3. 检查现有评审卡片和历史记录，确认报告对应目标草稿，Prompt 优化仍能使用报告。
4. 检查本地 `APP_DATA_DIR/agent-review/<run_id>/inputs/` 的不可变材料快照，以及内部执行记录的输入哈希、模型、会话与结果关联。
5. 在 DSH 审计中核对实际读取行为和只读工具边界。会话仅回读到 preset ID 不能单独证明运行时守卫已经生效。

材料上传全部成功后，CaseGen 最后上传清单，再发送评审任务。DSH 自动重命名的文件按返回路径写入清单。前端继续使用原有状态轮询，后端消费 DSH SSE。

`citations.json` 的 `label_scope=task` 表示采用与场景生成一致的任务级引用编号：同一编号跨测试点保持不变，取消勾选部分引用后也不填补编号空缺。`per_test_point_aliases` 只列出各测试点使用的任务级编号，不重新编号。任务提示会显式传入这一约定；更新 preset 时也应部署本目录的新版文案。

## 失败和重试

上传、权限、模型、preset、超时和结果校验错误会结束本次执行并保留草稿。查看现有任务错误或事件后，可通过原评审入口重试，新执行使用新的材料快照和会话。

`invalid_result` 包含 JSON 语法、字段结构与引用范围校验失败，任务错误和事件会保留具体校验原因。合法引用的 `E5`/`[E5]` 等拼写会统一为带括号编号；归一化不扩大本次材料允许的引用范围，未知编号仍会拒绝。

Agent 请求不自动重发。进程重启时，未完成的 DSH 评审会被标记为中断并尽力取消远端轮次，随后由用户手动重试。原 LLM 评审继续使用既有恢复方式。

成功或失败快照默认随任务保留，删除任务时清理对应执行记录和专属材料。完整材料、规则及工具内容不写入普通任务日志。

## 离线验证命令

在仓库根目录运行：

```bash
node deploy/dsh-presets/casegen-review-tool-restrict/selftest.mjs
node deploy/dsh-presets/casegen-tool-restrict/selftest.mjs
```

在 `backend/` 中运行：

```bash
.venv/bin/python -m pytest -q tests/test_review_agent.py tests/test_agent_gateway.py tests/test_review_pipeline.py tests/test_review_parse.py tests/test_pipeline_phase3.py tests/test_schema_migrations.py
.venv/bin/python -m pytest -q
```

这些自动化测试使用临时数据和模拟 DSH，不访问真实模型。真实模型效果与耗时需要在部署后单独联调记录。
