# CaseGen 生成阶段轻量多步增强与评审定向修订设计规格（P0 + P1 + P2）

- 日期：2026-12-08
- 状态：设计定稿，待 Codex 实施
- 适用范围：传统用例生成流水线的测试点规划（P1）、逐点场景生成（P0）与评审后草稿修订（P2）。
- 架构原则：**两端 Agent（检索 / 评审），中间确定性流水线（Workflow / Structured Multi-Pass）**。不引入 DSH Agent 依赖，保留实时流式体验、单点容错、本地 `ModelConfig` 与分级 Prompt 体系，100% 兼容既有 `finalize_task` 强校验与存量单元测试。

---

## 1 背景与总体目标

最新评测（[评测台账](../../评测台账.md) 8.2–8.4 节）表明：在严格同输入的 82 条核心原子基准上，不换模型仅靠轻量方案 A+，平台内 `DeepSeek-flash` 完整覆盖已达 **41.5%（34/82）**，追平 Codex GPT-6.2（41.5%）与 Claude Opus 5.5（41.5%），去重有效率 **93.5%** 居全场第一。当前残余瓶颈集中在三处：

1. **P0（场景生成长尾盲区）**：逐点生成时每个测试点仅见自身绑定证据与 1800 字前序摘要，落在测试点夹缝或漏绑证据中的细则无法补出；
2. **P1（测试点单轮规划随机波动）**：面对多阶段生命周期或多类型 × 多状态矩阵时，单轮拆解偶发遗漏核心子类型（如“本方最优”5 态、停复牌首成），或混入外围越界条款挤占配额；
3. **P2（评审闭环过重）**：评审 Agent 已能精准指出具体 `TC-xxx` 缺陷（`issues`）和缺口（`missing_scenarios`），但目前只能通过 `optimize-prompt` 整篇推倒重生成，既浪费成本又易把已写好的 90% 场景改退化。

本期交付三项高 ROI 能力，严格保持各自边界与可回退性：

| 编号 | 能力名称 | 接入位置 | 默认开关 | 前端改动 |
|---|---|---|---|---|
| **P0** | 场景生成模块级 Gap-Fill 补漏 Pass（方案 B） | `pipeline/generation.py` + `pipeline/context.py` | `ENABLE_GENERATION_GAP_FILL=false` | 无（复用现有 SSE 进度与草稿渲染） |
| **P1** | 测试点规划轻量自检 Pass | `pipeline/test_points.py` | `ENABLE_TEST_POINT_SELF_CHECK=false` | 无（结果仍进入人工测试点确认页） |
| **P2** | 评审意见 → 定向局部修订与补全 | `pipeline/revise.py` + `api/tasks.py` + `task_jobs.py` + `ReviewCard` / `TaskDetailView` | 显式人工触发，默认可用 | 评审区增加「按评审意见修订」弹窗与状态适配 |

> **为什么 P0 / P1 默认关闭？**
> 与 `REVIEW_EXECUTOR=llm`、`RETRIEVAL_EXECUTOR=standard` 保持一致：一是保证存量 540+ 单元测试零破坏（老测试按固定调用次数 mock `chat_fn`）；二是支持在 `project_id=8` 82 条原子基准上零改代码做同口径 A/B 对比，验证净收益后再在 `.env` 开启或切换默认。

---

## 2 配置项（`backend/app/config.py` 与 `backend/.env.example`）

新增以下环境变量配置，运行时统一从 `app.config` 动态读取（便于测试 `monkeypatch`）：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `ENABLE_GENERATION_GAP_FILL` | `false` | 布尔值；开启后在逐点场景生成结束后执行 1 次模块级 Gap-Fill 补漏 Pass |
| `GENERATION_GAP_FILL_MAX_CASES` | `2` | 正整数（最小 1，上限 8）；单次 Gap-Fill 最多保留的有效补漏场景数 |
| `ENABLE_TEST_POINT_SELF_CHECK` | `false` | 布尔值；开启后在测试点 Pass 1 完成后执行 1 次轻量结构化自检 Pass（推荐先单独开启 Gap-Fill） |
| `TEST_POINT_SELF_CHECK_MAX_ADDED` | `2` | 正整数（最小 1，上限 8）；单次自检最多允许额外新增的测试点数 |

---

## 3 P0 设计：场景生成模块级 Gap-Fill 补漏 Pass（方案 B）

### 3.1 触发条件

在 [generation.py](../../../backend/app/services/pipeline/generation.py) 的 `run_point_by_point_generation` 中，当全部 `confirmed_points` 逐点循环完成、且未触发手动停止（`_generation_stopped` 为假）时，满足以下**全部条件**才执行 Gap-Fill：

1. `bool(config.ENABLE_GENERATION_GAP_FILL)` 为真；
2. `granularity in {"standard", "detailed"}`（`compact` 精简模式不触发，避免违背精简定位）；
3. 任务存在至少 1 条有效已确认外部/知识引用（`effective_task_citations(session, task.id)` 非空；无引用时不做全量证据补漏，避免模型凭空发散）；
4. 逐点循环已产出非空 `point_chunks`。

### 3.2 输入构造（`backend/app/services/pipeline/context.py`）

新增纯辅助函数 `_build_gap_fill_messages(...)` 与 `_all_task_citations_text(session, task_id, max_chars=...)`：

- **System Prompt**：复用任务当前生效的 `system_prompt`（保留用户自定义/私有模板的格式规范），并追加紧凑的 Gap-Fill 专项指令段，强调：
  - 你的职责不是重复写作，而是做**全局覆盖审计与精准补漏**；
  - 只补充**同时满足以下 3 个条件**的高价值长尾场景：
    1. 严格属于需求 `[REQ]` 核心范围（严禁补相邻模块或外围前置校验）；
    2. 全量已确认证据中有明文规则支撑；
    3. 上方「已生成场景摘要」中完全未覆盖，或遗漏了关键具名对象/类型/精度/回退路径。
  - 若现有场景已充分覆盖、无高价值遗漏，**只输出单个标记 `NO_GAP`**，严禁强行凑数；
  - 最多输出 `max_cases`（默认 4）条场景；
  - 每条补漏场景必须遵循与主生成完全一致的 Markdown 结构，且：
    - 编号使用 `## TC-GAP-01`、`## TC-GAP-02` ...；
    - `- 优先级：` 必须是 `P0` / `P1` / `P2`；
    - `- 关联测试点：` **必须从下方「已确认测试点清单」中选择最贴近的已有 `TP-xxx`**（严禁编造新的 `TP-` 编号）；
    - `- 规则引用：` 只能使用下方「全量已确认证据」中存在的任务级编号（如 `[E1]`、`[REQ]`）。
- **User Prompt**：
  1. `# 需求背景 [REQ]`（标题、描述、生成粒度、关注标签）
  2. `# 已确认测试点清单（补漏场景必须归属到其中最贴近的 TP-xxx）`（`TP-001 | 标题 | 验证目标 | 维度 | 优先级`）
  3. `# 已生成全部场景摘要（严禁重复，仅补真正遗漏的高价值分支）`
     - 扩充摘要预算（如 4000 字符），复用 `_summarize_generated_chunk` 并在每条摘要中包含关联 `TP` 或引用（如 `- TC-001-01 [TP-001] 标题：验证目标`），确保模型看清全局已覆盖面。
  4. `# 全量已确认业务规则与引用证据`
     - 使用任务级全局编号（与 `_task_citation_label_map` 完全一致，受 `config.MAX_CONTEXT_CHARS` 字符预算保护）。
  5. 若存在 `supplemental_text`，通过 `_append_supplemental_context` 附加。

### 3.3 输出解析与确定性护栏

新增辅助函数 `_filter_and_normalize_gap_fill_chunk(...)`：

1. **哨兵识别**：去除首尾空白与可能的代码围栏后，若文本为空、等于 `NO_GAP` 或首行即 `NO_GAP` 且不含 `## TC-`/`## TS-` 标题，判定为无缺口（新增 0 条）。
2. **结构拆分**：调用 `split_case_draft(raw_text)`（解析异常时视为无效，丢弃并记录告警）。
3. **四重硬校验（逐条过滤，不合法条目直接丢弃并计入 `dropped_reasons`）**：
   - 必须命中合法的 `## TC-`/`## TS-` 标题（丢弃无标题的纯回退段落）；
   - `section["priority_present"]` 为真；
   - `section["test_point_keys"]` 非空，且**全部属于当前 `confirmed_points` 的 `stable_key` 白名单**（从根源保证 `finalize_task` 强校验 100% 通过）；
   - 规则引用白名单校验：解析 `parse_case_detail(section)["citation_ids"]`，若包含任何不在有效任务引用标签白名单（允许 `REQ` 及任务级所有有效 `E#`/`S#`/`#` 编号）内的编号，丢弃该条（防幻觉引证）。
4. **上限与编号防撞**：
   - 按 `config.GENERATION_GAP_FILL_MAX_CASES` 截断保留条数；
   - 将保留条目的编号统一归一到不与 `seen_case_keys` 冲突的 `TC-GAP-01`、`TC-GAP-02`...，并更新 `seen_case_keys`。

### 3.4 容错、流式与可观测性

- 执行前发送 `task_stream.status(stream_task_id, status="generating", message="正在执行全局覆盖核对与缺口补全…")`；
- 再次检查 `_generation_stopped(session, task)`，若已手动停止则立刻中止返回；
- Gap-Fill 调用采用非流式 `invoke_chat(..., stage="generate", stream=False)`（避免模型先输出 `NO_GAP` 或未校验内容污染实时预览流）；校验通过后再把有效补漏 Markdown 通过 `task_stream.delta(stream_task_id, "\n\n" + gap_md)` 一次性追加推送，并 append 到 `point_chunks`；
- **静默容错**：若 Gap-Fill 抛 `LLMError` 或其他非中止异常，**绝不导致整批任务失败**，记录 `TaskEvent(step="generate", message="模块级缺口补全跳过（降级保留逐点结果）", detail=...)` 后正常落库逐点草稿；
- **可观测性**：在 `TaskEvent` 中记录 `gap_fill_enabled`、`gap_fill_status`（`added` / `no_gap` / `skipped_error` / `all_dropped`）、`gap_fill_added`、`gap_fill_case_keys`、`gap_fill_dropped`。

---

## 4 P1 设计：测试点规划轻量自检 Pass

### 4.1 触发条件

在 [test_points.py](../../../backend/app/services/pipeline/test_points.py) 的 `run_generate_test_points` 中，Pass 1 成功解析得到 `points`（且非确定性 fallback 单点）之后、`create_test_point_checkpoint` 之前，满足以下全部条件时执行 Pass 2：

1. `bool(config.ENABLE_TEST_POINT_SELF_CHECK)` 为真；
2. `granularity in {"standard", "detailed"}`；
3. `context.get("citations")` 非空（有外部证据可供核对）。

### 4.2 自检输入与输出契约

- **输入**：`[REQ]`（标题、描述、生成粒度、测试维度）+ `# 已确认证据`（`context["text"]`）+ `# 可用引用 ID`（`citation_directory`）+ `# 初版测试点列表`（Pass 1 产出的精简 JSON，引用字段还原为 `model_citation_label`）+ 可选补充上下文。
- **要求输出的严格极简 JSON 契约**（无 Markdown 代码围栏或额外说明；仅输出增量变更，不强制输出冗长 `rule_inventory`，后端向后兼容可选 `rule_inventory`；严禁为润色重写全部测试点；严禁通过 `add` 引入外围越界条款）：

```json
{
  "drop_keys": ["TP-007"],
  "refine": [
    {
      "stable_key": "TP-004",
      "title": "开盘价不同最小变动价位精度舍入验证",
      "verification_goal": "验证 0.01 与 0.001 两种价格精度下的开盘价计算与舍入规则",
      "dimension": "boundary",
      "priority": "P1",
      "citation_ids": ["[E2]"]
    }
  ],
  "add": [
    {
      "title": "本方最优市价订单各状态撤单验证",
      "verification_goal": "验证本方最优价格市价订单在已报、部成、全成、已撤、失败状态下的撤单处理",
      "dimension": "positive",
      "priority": "P0",
      "citation_ids": ["[E1]", "[E3]"]
    }
  ]
}
```

### 4.3 后端确定性合并与护栏

新增纯函数 `_apply_test_point_self_check_patch(...)`：

1. **解析**：复用 `extract_json_payload` 解析模型输出；若非 `dict`，视为自检失败直接回退 Pass 1。
2. **防误删护栏（`drop_keys`）**：
   - 仅处理存在于 Pass 1 中的 `stable_key`；
   - 若删除后剩余数量 `< 1`（或删除超过 Pass 1 总数的 50%），为防过度激进误删，忽略本次 `drop_keys` 并记入告警。
3. **定向精炼（`refine`）**：
   - 仅处理存在于保留集合中的 `stable_key`；
   - 对 `title`、`verification_goal`、`dimension`、`priority`、`citation_ids` 执行与 `normalize_model_points` 同口径的校验（`dimension` 必须在 `task_dimensions(task)` 内，否则保留原值；`priority` 必须是 `P0`/`P1`/`P2`，否则保留原值；`citation_ids` 仅映射合法 `citation_label_map`，若映射后为空则保留原 `citation_ids`）。
4. **受控增补（`add`）**：
   - 最多保留 `config.TEST_POINT_SELF_CHECK_MAX_ADDED`（默认 4）条有效新增项；
   - 每条必须有非空 `title` 与 `verification_goal`，按同口径校验 `dimension`、`priority` 与 `citation_ids`，并与已有测试点按归一化标题去重。
5. **重新编号与落库**：
   - 合并完成后统一按顺序重排 `sort_order = 0..N-1` 与连续 `stable_key = TP-001..TP-NNN`；
   - `rule_inventory` 仅用于促进模型结构化盘点及可选写入 `TaskEvent` 诊断（截断长度，不新增数据库表或列）。
6. **静默回退**：
   - Pass 2 调用使用 `invoke_chat(chat_fn, model=model, messages=..., stage="test_points", stream=False)`；
   - 任何 `LLMError`、JSON 解析异常或校验异常，**静默回退到 Pass 1 结果**并写一条 `TaskEvent(step="test_points", ...)`，不影响进入 `awaiting_test_point_confirmation`。

---

## 5 P2 设计：评审意见 → 定向局部修订与补全闭环

### 5.1 产品流程与状态机设计

评审完成后，用户不需要通过 `optimize-prompt` 整篇推倒重来，而是可以直接基于当前评审报告的 `issues` 与 `missing_scenarios` 发起**定向局部修订**：

- **状态流转**（[task_state.py](../../../backend/app/services/task_state.py)）：
  - 新增状态 `revising`（前端字典标签：`修订中`，tag 类型 `warning`，纳入 `IN_PROGRESS_STATUSES`、`api/tasks.py` `_BUSY`、`task_jobs.py` `_fail_if_stuck` 与 `recover_generation_jobs`）；
  - 允许流转：
    - `reviewed -> revising`
    - `failed -> revising`（便于修订失败后重试）
    - `revising -> generated`（修订完成后产出全新未评审草稿 `v(n+1)`，任务回到 `generated`，主操作栏立即出现 **「Agent 评审」** 与 **「终版」**，天然支持“修订 → 复审 → 终版”闭环！）
    - `revising -> failed`（失败时保留原草稿 `v(n)` 与原评审结果，不覆盖任何历史产物）
- **版本与历史保留**：
  - 每次修订基于 `review.draft_id` 对应的草稿 `base_draft` 生成一份新的 `CaseDraft`（`version = _next_draft_version(session, task.id)`，`prompt_version_ref = f"revise:review#{review.id}:from_v{base_draft.version}"`）；
  - 自动调用 `_link_draft_to_test_points(session, new_draft, confirmed_points)` 更新测试点覆盖关联；
  - 旧草稿和历史评审完整保留，用户可在前端草稿版本 Tab 间自由切换对比或回选旧版终版。

### 5.2 API 与 Schema 契约

在 [backend/app/schemas/tasks.py](../../../backend/app/schemas/tasks.py) 与 [backend/app/api/tasks.py](../../../backend/app/api/tasks.py) 新增：

- **接口**：`POST /api/tasks/{task_id}/revise-from-review`（支持 `?wait=true` 同步执行以便测试，默认异步进入后台任务 `job_revise_from_review`）
- **请求体 `ReviseFromReviewBody`**：
  ```python
  class ReviseFromReviewBody(BaseModel):
      review_id: Optional[int] = None
      selected_issue_indices: Optional[list[int]] = None
      selected_missing_indices: Optional[list[int]] = None
      extra_instruction: str = ""
  ```
  - 校验规则：
    1. 遵循现有任务权限校验（`_ensure_task_prompt_accessible`、项目范围校验）；
    2. `task.status` 必须为 `reviewed` 或 `failed`（处于 `_BUSY` 时直接返回当前 `TaskOut`；其他不允许状态返回 `400`）；
    3. 定位目标评审（指定 `review_id` 须属于当前 `task_id`，省略时取最新 `ReviewResult`；不存在返回 `400`）及其绑定的 `base_draft`（不存在返回 `400`）；
    4. 解析评审 `payload_json` 中的 `issues` 和 `missing_scenarios`：
       - 若 `selected_issue_indices` 为 `None`，默认选中所有以 `[严重]` 或 `[一般]` 开头的项（若都未匹配且 `issues` 非空则全选 `issues`）；
       - 若 `selected_missing_indices` 为 `None`，默认全选 `missing_scenarios`；
       - 索引越界返回 `400`；最终选中的 `issues` 与 `missing_scenarios` 均为空且 `extra_instruction.strip()` 为空时返回 `400`（提示至少选择一项评审意见或填写修订说明）。
- **响应**：`TaskOut`（遵循与 `/review`、`/optimize-prompt` 完全一致的异步任务契约）。

### 5.3 核心修订算法（`backend/app/services/pipeline/revise.py`）

新增独立模块 `backend/app/services/pipeline/revise.py`，并在 `pipeline/__init__.py`、`task_pipeline.py` 导出 `run_revise_from_review` 及测试钩子 `_REVISE_CHAT_FN`（同时兼容 `chat_fn` / `_PIPELINE_CHAT_FN`）：

1. **拆分基准草稿**：
   - 使用 `split_case_draft(base_draft.content_md)` 将原草稿拆分为有序的 `sections`（保持原有顺序与内容），建立 `key_to_index` 映射与 `seen_case_keys`。
   - 加载当前已确认的 `confirmed_points`（允许历史无检查点任务兼容：有检查点时强校验 `TP-xxx` 白名单，无检查点时不阻断）。
2. **分流选中的 `issues`**：
   - 用正则 `\b((?:TC|TS)-[A-Za-z0-9][A-Za-z0-9_.-]*)\b`（大小写不敏感）从每条选中的 issue 提取显式定位到的、且**真实存在于 `base_draft` 中**的 `case_key`；
   - 分为两组：
     - `targeted_issues`：按命中的 `case_key` 聚合（明确要改哪几条已有用例）；
     - `global_issues`：未提及任何具体 `case_key` 的整体性问题。
3. **步骤 A：局部原位修改（当 `targeted_issues` 非空时，1 次 LLM 调用）**
   - 仅提取被点名的目标 `sections` 原文（**不把未报错的 90% 用例交给模型重写**）；
   - 输入：`[REQ]` + 全量已确认证据（任务级 `[E#]` 编号）+ 已确认 `TP` 目录 + 待修订的 `TC-xxx` 原文块 + 对应 `targeted_issues` + 可选 `extra_instruction`；
   - 严格指令：
     - 仅输出修订后的目标 `TC-xxx` 完整 Markdown，保持每个被修订条目的原 `case_key` 不变；
     - 遵循当前 `generate` 提示词规范（不编造实例数据、无 `<...>` 占位符、保留合法 `TP-xxx` 和 `[E#]` 引用）；
     - 不得输出未要求修改的其他用例。
   - 后端校验与原位替换：
     - 用 `split_case_draft` 解析输出，仅接受 `case_key` 在目标集合内、且通过 `priority_present` 与 `TP-xxx` 白名单校验的条目；
     - 按 `case_key` **原位替换**到 `sections` 中；未报错的条目 **100% 字节级原样保留**；
     - 若某目标条目校验未通过，保留原条不破坏整篇草稿，并记入 `skipped_targets`。
4. **步骤 B：定向补全（当 `selected_missing` 非空，或 `global_issues` 非空，或仅有 `extra_instruction` 时，1 次 LLM 调用）**
   - 复用 P0（方案二）的补全提示词骨架与校验护栏，输入：`[REQ]` + 全量已确认证据 + 已确认 `TP` 目录 + 当前草稿全量摘要（含步骤 A 修订后的最新标题/目标）+ `selected_missing` / `global_issues` / `extra_instruction`；
   - 要求模型仅针对上述缺失场景/问题生成新增测试场景 Markdown，编号采用 `## TC-REV-01`、`## TC-REV-02` ...；
   - 后端逐条做 `priority_present`、`TP-xxx` 白名单、`[E#]` 引用白名单与 `seen_case_keys` 防撞校验，合法条目追加到 `sections` 末尾。
5. **零有效变更保护与落库**：
   - 若步骤 A 和步骤 B 合计既没有成功替换任何旧条目，也没有成功新增任何新条目，则抛出明确错误进入 `failed`（“未能生成符合规范的修订内容，原草稿已保留”），绝不写入一份无变化的空壳新版本；
   - 合并 `"\n\n".join(item["content_md"] for item in sections)` 写入新的 `CaseDraft`；
   - 关联 `_link_draft_to_test_points`；
   - 状态 `revising -> generated`，写入 `TaskEvent(step="revise", message=f"定向修订完成，生成 draft v{version}（修改 {len(modified_keys)} 条，新增 {len(added_keys)} 条，保留未改动 {preserved_count} 条）", detail=...)`。

### 5.4 后台任务与进程重启恢复（`backend/app/services/task_jobs.py`）

- 新增 `job_revise_from_review(task_id, review_id=..., selected_issue_indices=..., selected_missing_indices=..., extra_instruction=...)`：
  - 遵循现有 `_claim_job` → `_acquire_task_slot` → `_verify_claim_after_slot` 并发槽位与归属锁机制；
- 更新 `_fail_if_stuck` 与 `recover_generation_jobs`：
  - 将 `"revising"` 加入进行中状态集合；
  - 进程重启时若发现任务停留在 `"revising"`，标记为 `failed`（提示“服务重启导致定向修订中断，请重新发起修订”），不自动盲目重发 LLM 请求（避免丢失用户勾选参数或重复生成）。

### 5.5 前端交互（轻量、零破坏现有布局）

涉及文件：
- [frontend/src/utils/caseDictionaries.ts](../../../frontend/src/utils/caseDictionaries.ts)：新增 `revising: '修订中'` 与 tag 类型 `'warning'`；
- [frontend/src/api/tasks.ts](../../../frontend/src/api/tasks.ts)：
  - `IN_PROGRESS_STATUSES` 增加 `'revising'`；
  - 新增 `ReviseFromReviewRequest` 与 `reviseFromReviewTask(id, body)`；
- [frontend/src/components/ReviewCard.vue](../../../frontend/src/components/ReviewCard.vue) & [frontend/src/components/task/TaskSidebarPanel.vue](../../../frontend/src/components/task/TaskSidebarPanel.vue)：
  - 当任务处于 `reviewed`（非终版）且存在 `issues` 或 `missing_scenarios` 时，在 `ReviewCard` 头部/底部提供「定向修订草稿」按钮（同时在 `TaskDetailView.vue` 的 `reviewed` 操作栏也可提供「按评审修订」主操作入口，与「优化 Prompt」「再生成」「终版」并列）；
- [frontend/src/components/task/TaskActionDialogs.vue](../../../frontend/src/components/task/TaskActionDialogs.vue)：
  - 新增轻量修订弹窗：
    - 列出本次评审的 `issues`（复选框，默认勾选 `[严重]`/`[一般]`）与 `missing_scenarios`（复选框，默认全选）；
    - 提供可选的补充说明输入框（`extra_instruction`）；
    - 提示文案明确说明“未涉及的用例保持原样，修订后生成新版本草稿并可再次评审”；
- [frontend/src/composables/useTaskActions.ts](../../../frontend/src/composables/useTaskActions.ts) & [frontend/src/views/TaskDetailView.vue](../../../frontend/src/views/TaskDetailView.vue)：
  - 接入弹窗状态、提交调用与轮询刷新；修订完成后自动切到新草稿 Tab；
  - `onRetryFailed` 若检测到上次失败 step 为 `revise`，提示用户打开修订弹窗或重新发起修订。

---

## 6 验收与测试要求

1. **后端单元测试（全部使用 `tmp_app_data` 与 mock `chat_fn`，严禁访问真实模型）**：
   - **P0 测试**（新增 `backend/tests/test_generation_gap_fill.py`）：
     - 开关默认关闭时不触发额外调用；
     - 开关开启后：`standard`/`detailed` 正常补出新场景并自动归一为 `TC-GAP-01`、建立 `DraftTestPointLink`、能顺利通过 `finalize_task`；
     - `compact` 粒度或无外部证据时不触发；
     - `NO_GAP` 响应时不追加任何内容；
     - 含未知 `TP-xxx`、未知 `[E#]` 或缺少优先级的补漏条目被确定性丢弃；
     - 超出 `GENERATION_GAP_FILL_MAX_CASES` 时正确截断；
     - Gap-Fill 抛出 `LLMError` 时静默降级，仍正常落库逐点草稿且任务状态为 `generated`；
     - 手动停止时协作退出。
   - **P1 测试**（新增 `backend/tests/test_test_point_self_check.py`）：
     - 开关默认关闭时不触发额外调用；
     - 开关开启后：正常应用 `drop_keys` + `refine` + `add`，重排连续 `TP-001..TP-N` 并校验 `citation_ids`；
     - 过度删除保护（`drop_keys` 企图清空或删超半数时被拦截保留）；
     - `add` 超出 `TEST_POINT_SELF_CHECK_MAX_ADDED` 时正确截断；
     - 自检抛 `LLMError` 或返回非法 JSON 时静默回退 Pass 1 结果；
     - `compact` 粒度或无外部证据时不触发。
   - **P2 测试**（新增 `backend/tests/test_revise_from_review.py`）：
     - 状态机流转测试（`reviewed -> revising -> generated`、`revising -> failed`、`failed -> revising`）；
     - 局部修改：精确匹配 `issues` 中的 `TC-xxx`，仅替换被点名用例，验证未点名用例 **100% 字节级未变**；
     - 定向补全：基于 `missing_scenarios` 追加合法新场景（防撞编号 + `TP-xxx` 与 `[E#]` 白名单校验）；
     - 混合模式：同时局部修改 + 定向补全，生成 `CaseDraft v(n+1)`、保留 `v(n)`、正确建立 `DraftTestPointLink` 且可通过 `finalize_task`；
     - 边界与错误校验：空选择返回 400、越界索引返回 400、无效 `review_id` 返回 400、零有效变更时失败且不产生新草稿版本、服务重启恢复将 `revising` 置为 `failed`；
     - 权限保护：私有提示词任务的权限边界校验不回归。
2. **全量回归**：
   - `cd backend && .venv/bin/python -m pytest -q` 全量通过（零破坏存量 540+ 用例）；
   - `cd frontend && npm run build` 类型检查与生产构建通过。
