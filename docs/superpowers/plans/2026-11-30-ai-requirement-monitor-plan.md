# AI 需求监控模块 — CaseGen 融合开发计划与需求编号台账

- **制定日期**：2026-11-30
- **源设计文档**：`ai_requirement_monitor_design.md`（v3）
- **实施策略**：混合分阶段一体化落地（CaseGen 平台接口底座 + 内置轻量监控引擎 + 生产组件可插拔抽象）

---

## 一、需求编号台账（全量 Phase 1 ~ Phase 5）

| 需求编号 | 阶段 | 名称 | 核心能力与验收边界 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| `REQ-MON-001` | Phase 1 | 数据模型扩展与 `0007` 迁移 | 扩展 `delivery_versions`、`requirements`；新增 `service_tokens`、`requirement_baselines` 表；幂等 `0007_req_monitor_platform_api` 迁移 | 已完成 |
| `REQ-MON-002` | Phase 1 | 服务账号 Token 认证与管理 | 项目级 `cg_sa_...` Token 签发/查看/吊销与 `Authorization: Bearer` 跨项目隔离认证。req_monitor 令牌限绑定项目的版本、需求和监控接口 | 已完成 |
| `REQ-MON-003` | Phase 1 | 版本幂等创建与 `external_key` 查询 | `POST /api/versions` 按 `(project_id, external_key)` 幂等返回；支持按 `external_key`/`name` 精确查询 | 已完成 |
| `REQ-MON-004` | Phase 1 | 版本需求 `batchUpsert` 与人工防覆盖 | `POST /api/versions/{id}/requirements:batchUpsert` 逐条容错同步并维护 `RequirementBaseline`；`skip_manual_edited` 保护人工编辑字段 | 已完成 |
| `REQ-MON-005` | Phase 1 | 需求跨版本历史时间线与 Phase 1 前端 | `GET /api/requirements/{id}/timeline` 跨版本快照聚合；项目管理服务账号抽屉与需求时间线页签 | 已完成 |
| `REQ-MON-006` | Phase 2 | 监控数据模型与 `0008` 迁移 | 新增 `monitor_configs`、`monitor_deliveries`、`monitor_documents`、`monitor_doc_sections`、`monitor_change_units`、`monitor_manifest_items`、`monitor_req_snapshots`、`monitor_req_change_links`、`monitor_req_section_links` 与 `0008_req_monitor_core_tables` 幂等迁移 | 已完成 |
| `REQ-MON-007` | Phase 2 | 可插拔存储/执行器/索引抽象层 | 实现 `BlobStorage`（本地 `data/req_monitor/` + S3 适配骨架）、`PipelineRunner`（线程池并发控制/重启恢复 + Celery 适配骨架）、`SectionIndex`（SQLite FTS5/RRF + ES/Milvus 适配骨架） | 已完成 |
| `REQ-MON-008` | Phase 2 | 安全解包、固定清单解析与外部触发 | 支持 `zip`/`tar`/`tar.gz` 安全解包（sha256/防路径穿越/GBK 中文兼容）、固定格式 Excel/CSV 清单解析、Jira 批量 JQL 采集（含离线清单模式）、Artifactory Webhook 验签/静默窗口与 AQL 轮询 | 已完成 |
| `REQ-MON-009` | Phase 3 | 文档转 Markdown 去噪与修订记录解析 | 支持 `.docx`/`.pdf`/`.md`/`.txt`（可选 `.doc`/PDF 预览 via LibreOffice）转规范化 Markdown、章节树（编号与标题分离、页码范围）、图片 sha256 去重与修订记录表结构化抽离 | 已完成 |
| `REQ-MON-010` | Phase 3 | 跨版本章节对齐、Diff 引擎与首版全文模式 | 按 `doc_identity` 跨版本对齐文档，两轮章节对齐分配稳定 `section_lineage_id`，段落级 `difflib` 过滤微小噪声产出 `MonitorChangeUnit`；首个版本自动走全文检索基线模式 | 已完成 |
| `REQ-MON-011` | Phase 4 | 需求定位、上下文补充、LLM 汇总与版本对比 | 变更单元混合 RRF 召回 + LLM 确认（支持离线确定性兜底与 `AI待确认` 标签）、全量文档 + 1:N 外部知识库补充上下文、结构化汇总（需求/缺陷双模板）、新增/变更/延续/移除与未关联变更判定并同步回平台 | 已完成 |
| `REQ-MON-012` | Phase 4 | 流水线控制、人工纠偏与可选导出/通知 | 支持失败阶段续跑、切换基线重跑、单需求重跑、人工修正需求↔章节关联写回基线、未关联变更转建需求/忽略、可选 GitLab 快照与 IM Webhook 通知 | 已完成 |
| `REQ-MON-013` | Phase 2–4 | 需求监控中心（`/req-monitor`）与监控配置抽屉 | 前端新增需求监控中心（流水线列表/阶段进度/手动上传交付包/续跑/轮询）及项目管理页「需求监控配置」抽屉（仅管理员） | 已完成 |
| `REQ-MON-014` | Phase 3–4 | 独立版本详情页（`/versions/:id`）与文档/Diff 查看器 | 版本详情页 6 大标签（概览/需求变更列表/交付物预览 PDF & MD 章节树/双版本左右分栏 Diff/未关联变更/下游产物） | 已完成 |
| `REQ-MON-015` | Phase 4 | 需求管理增强与引用出处精准跳转 | 需求管理新增变更分类与 `AI待确认` 筛选、置信度与人工锁展示；引用出处点击直达版本详情文档 Diff/页码高亮 | 已完成 |
| `REQ-MON-016` | Phase 5 | 回归评测脚本与全量自动化测试 | 新增 `tools/req_monitor_eval/` 离线评测工具与 `backend/tests/test_req_monitor_pipeline.py` 全链路集成单测，确保全量 `pytest` 与 `npm run build` 零失败 | 已完成 |
| `REQ-MON-017` | E2E 演示 | 个人博客系统 E2E 演示数据构建与导入脚本 | 构建个人博客系统 `V1.0.0` / `V1.1.0` 真实交付包（含 Excel 交付清单、Word 需求规格与修订记录、接口与概要设计文档），通过真实流水线导入「竞价测试」空间并补齐手工规划版本及下游任务/评审/用例数据，提供幂等 CLI 与自动化单测 | 已完成 |
| `REQ-MON-018` | LLM 专项测试 | 需求监控模型链路兼容优化、Mock 单元测试与真实模型实测 | 修复 `responses` 协议 `thinking` 参数兼容并增强 LLM 汇总/降级可观测日志与 `resynthesize` 开关；新增 7 个 Mock 单元测试（`backend/tests/test_req_monitor_llm.py`）与默认真实模型端到端实测脚本（`tools/req_monitor_eval/run_live_llm_check.py`） | 已完成 |
| `REQ-MON-019` | 需求四维属性 | 后端四维独立属性模型、迁移 `0009` 与流水线/LLM 融合 | 新增 `requirements.source_blocks_json`（迁移 `0009_requirement_source_blocks`）独立存储 Jira 抓取、Diff 关联正文、知识库关联与用户额外补充；更新补充内容不锁定 `description`；流水线将完整四维内容结构化喂入 LLM 汇总并自动保留人工补充 | 已完成 |
| `REQ-MON-020` | 需求四维属性 | 前端需求详情整体汇总 + 四维折叠明细与内联补充编辑 | 改造 `RequirementWorkflowDrawer.vue` 与 `RequirementFormDialog.vue`：顶部呈现整体需求汇总、验收标准/测试重点/缺口及来源变更重汇总入口，下方折叠面板按需展开 4 块来源属性并支持内联编辑用户额外补充 | 已完成 |
| `REQ-MON-021` | 需求编辑与工作台联动 | 需求独立编辑页（含四类来源信息）与用例生成页需求单号展示 | 新增 `/requirements/:id` 独立需求编辑与全流程页（替代列表点击抽屉），完整展示并编辑 4 类需求来源属性；工作台（`/`）从需求跳转或选择已有需求时补充展示与检索 `external_key` 需求单号 | 已完成 |

---

## 二、E2E 演示数据构建与功能演示指南（`REQ-MON-017`）

### 2.1 一键构建与导入命令

在仓库根目录执行（离线、幂等，不会改动「默认空间」`project_id=1`，也不访问任何真实外网服务）：

```powershell
.\backend\.venv\Scripts\python.exe backend/scripts/seed_blog_e2e_demo.py --project-name 竞价测试
```

常用参数：
- `--project-name 竞价测试`：按项目名称定位目标项目空间（默认 `竞价测试`）
- `--project-id <id>`：直接指定目标项目 ID（优先级高于 `--project-name`）
- `--output-dir fixtures/blog_e2e_demo`：输出可二次上传演示的交付压缩包目录
- `--no-import`：仅生成 `.zip` 交付包，不写入数据库

### 2.2 生成交付包说明

| 文件路径 | 版本 | 包含文档与清单 | 演进模式 |
| :--- | :--- | :--- | :--- |
| `fixtures/blog_e2e_demo/blog-V1.0.0.zip` | `V1.0.0` | `交付清单_V1.0.0.xlsx`（5 条：4 新功能 + 1 缺陷修复）、`个人博客_需求规格.docx`（含修订记录表）、`个人博客_接口文档.md`、`个人博客_概要设计.md` | 首版全文基线（`first_import` / `fulltext`） |
| `fixtures/blog_e2e_demo/blog-V1.1.0.zip` | `V1.1.0` | `交付清单_V1.1.0.xlsx`（4 条：1 变更 + 1 新功能 + 2 缺陷修复）、增量 Word 需求规格（含 V1.1.0 修订记录、修改 2.1/2.3、删除 2.4、新增 2.4/2.5）、接口与设计文档 | 跨版本 Diff 增量比对（`diff`） |

### 2.3 演示覆盖矩阵（竞价测试空间）

- **需求监控中心（`/req-monitor`）**：查看 `V1.0.0` 与 `V1.1.0` 流水线阶段耗时、解析日志、变更汇总统计，也可直接使用 `fixtures/blog_e2e_demo/` 下的压缩包演示手动上传触发。
- **版本列表与版本详情（`/versions`、`/versions/:id`）**：查看 `V1.0.0`（已发布）、`V1.1.0`（测试中）、`V1.2.0`（手工规划）三版交付；进入 `V1.1.0` 详情页可体验「概览统计」「需求变更列表（覆盖 `modified`/`added`/`continued`/`continued_doc_changed`/`removed`）」「交付物预览」「文档章节双栏 Diff」「未关联变更（护眼深色配色与进度条、认证恢复码改造）」「下游流程与产物」。
- **需求管理（`/requirements`）**：筛选版本、`feature`/`bugfix` 类型、变更分类、`AI待确认` 标签；点击引用出处跳转版本文档高亮；查看 `BLOG-101` 跨版本历史时间线及 `BLOG-101`/`BLOG-105`/`BLOG-106` 下游任务、评审分与用例明细。
