# 当前状态审计（P0 交付）

> 审计日期 2026-12-05；2026-12-06 补充多 Agent / 知识检索、有界循环、`application_runtime` 生成路径三节，并按当次门禁结果更正测试计数。对象是仓库当前工作树，不是设计稿。
> 方法：逐文件读取源码 → 复跑测试 → 启动前后端做浏览器冒烟。
> 本文只写"代码里确实存在、且能被测试或手工操作复现"的能力；设计过但没实现的，一律进第 4 节。

## 1. 审计方法

| 手段 | 覆盖范围 |
|---|---|
| 源码阅读 | `tech/flowstudio_contracts/`、`backend/app/`、`backend/flowstudio_orchestration/`、`backend/flowstudio_pm/`、`backend/migrations/`、`frontend/src/` |
| 契约核对 | `tech/scripts/export_contracts.py --check`（29 个生成产物）、`backend/tools/export_openapi.py`（41 个操作） |
| 测试 | `./.venv/Scripts/python.exe -m pytest -p no:warnings -q`；`cd frontend && npx tsc --noEmit && npm test` |
| 手工冒烟 | 后端 `uvicorn` + 前端 `vite`，走通"生成草稿 → 模块下钻 → 冻结 → 只读快照 → 恢复 → 导入" |

## 2. 仓库实际结构

| 目录 | 内容 | 状态 |
|---|---|---|
| `tech/flowstudio_contracts/` | Pydantic 契约、`NodeRegistry`、`IssueCode`、OpenAPI/JSON Schema 声明 | 现有，P1 扩展 |
| `tech/artifacts/` | 生成的 JSON Schema、OpenAPI、样例 | 现有，随契约重新生成 |
| `backend/app/` | FastAPI 应用、领域校验/编译、服务层、仓储、SQLite 表 | 现有，P1 扩展 |
| `backend/flowstudio_orchestration/` | 确定性编排（Kahn 分层、并行批次） | 现有，未改动 |
| `backend/flowstudio_pm/` | PM Agent（DeepSeek provider、预算、候选任务） | 现有，未改动 |
| `backend/migrations/` | Alembic 迁移（3 个） | P1 新增 `4a7d9c2e5b81` |
| `frontend/src/` | React + TypeScript + React Flow 工作台 | 现有，P1 新增工作流页签 |
| `scripts/` | `verify_all.ps1` 统一门禁 | 现有 |
| `delivery/`、`evidence/` | 交付报告与验收证据 | 现有 |

## 3. 已存在的能力（有代码、有测试）

### 3.1 契约层

- `tech/flowstudio_contracts/` 是唯一的类型来源：后端、前端生成类型、OpenAPI 都从它派生。
- 契约声明 **41 个操作**（`tech/flowstudio_contracts/api.py`），其中 **14 个**属于工作流（草稿列表、创建草稿、读取、保存、校验、冻结、版本列表、版本详情、导出、导入、恢复、草案预览、生成草案、应用草案）。`GET /projects/{project_id}/workflows` 分页列出草稿身份与来源，浏览器清空 `localStorage` 后仍能重新打开服务端已有草稿；前端先按列表发现草稿，重复创建只在真正的并发窗口里兜底，命中 `DUPLICATE_ID` 后自动改为打开既有草稿。
- `IssueCode` 共 **44 个**：原有 21 个（规格/依赖/需求覆盖等）+ P1 新增 15 个（12 个工作流结构/绑定/执行器 + 3 个模块）+ 第二轮补强 7 个（`BRANCH_MERGE_MISMATCH`/`TYPE_MISMATCH`/`INVALID_EXECUTION_POLICY`/`UNKNOWN_PERMISSION` 及既有的 `MISSING_INPUT`、`INVALID_NODE_CONFIG`、`INVALID_BINDING` 复用）+ 执行交接新增 `EXECUTION_NOT_READY`。`POST /executions` 因版本未就绪被拒时返回该码，不再误报 `SOURCE_MISMATCH`。
- 生成产物 29 个文件，`export_contracts.py --check` 与 `export_openapi.py` 均通过。

### 3.2 规格、规划与计划版本

- 项目 → 规格 → 不可变 `SpecRevision` 的保存与分页读取。
- PM Agent 走 `PlanningRun` 队列：REAL 调 DeepSeek，TEST 用显式 fixture；无密钥返回 `MODEL_AUTH`，不伪造结果。密钥从环境变量 `DEEPSEEK_API_KEY` 读取；直接裸跑 `uvicorn` 不会加载 `backend/.env`，需自行注入，`backend/scripts/dev.ps1` 会用 `--env-file` 读取。
- 规划提示词（`pm-v2`）面向任意领域：规格可以是软件、活动、研究、运营、内容等项目，不默认使用 Agent、代码或工具；任务数量按粒度预算（粗略 3–8、标准 6–15、细致 10–30）约束，超限先要求模型合并一次，仍超限则保留候选而不截断任务。
- 真实模型实测（2026-12-06，`deepseek-flash`，standard）：非软件规格「社区读书会系列活动」（5 条需求）得到 `SUCCEEDED`、7 个任务（落在 6–15 预算内）、R1–R5 全覆盖，提案中没有「开发/软件/代码/接口/前端/后端/部署/测试」等默认软件术语；同计划确定性编译为 `start → mod-planning → mod-consolidation → mod-execution → end`，三个模块内部各有 `start → 任务 → end`，可直接下钻。证据：`evidence/real-nonsoftware-plan.json`。
- 候选任务经结构 + 图校验后，按 `expected_revision`（CAS）保存为不可变 `PlanRevision`；画布布局 `Layout` 独立按 `plan_revision_id` 保存。
- 规划运行失败码（`RunFailureCode`）与缺陷码（`IssueCode`）分开，不靠字符串猜语义。

### 3.3 编排与校验

- `flowstudio_orchestration` 只做确定性计算：依赖、阶段、Kahn 分层、并行批次；不调模型。
- `workflow_validation.py` 是纯函数校验器：输入 `WorkflowDefinition` + 需求 ID 列表，输出结构化缺陷（`code / severity / path / message / task_ids / edges / suggestion`）。
- 第二轮补强四类检查（`backend/app/domain/workflow_validation.py`）：
  - `_branch_merge_issues`：条件/人工分支必须汇合到同一个 merge 节点，否则 `BRANCH_MERGE_MISMATCH`；
  - `_type_issues`：上下游**都**声明 `field_types` 时才比较类型，不一致报 `TYPE_MISMATCH`，未知类型报 `INVALID_NODE_CONFIG`；
  - `_policy_issues` / `_definition_policy_issues`：节点级与工作流级执行策略的取值域（超时、重试、预算、步数）+ 权限重复（error）与未知权限（`UNKNOWN_PERMISSION`，warning）；
  - `_input_coverage_issues`：节点已开始绑定时，声明的输入字段必须被绑定覆盖，否则 `MISSING_INPUT`；未绑定时不触发，避免误判旧草稿。

### 3.4 工作流（P1 新增，已落库）

| 能力 | 实现位置 | 证据 |
|---|---|---|
| 十五种节点 + 端口 + 必需配置 | `tech/flowstudio_contracts/node_registry.py` | `NODE_SPECS`（15 项）；`test_workflow_contracts.py` |
| 控制边 / 数据绑定 / 资源绑定三类关系分离 | `workflow_nodes.py` | 校验与 API 测试 |
| 模块（子工作流）折叠与下钻 | `workflow_nodes.py` 的 `WorkflowModule` | 9 任务 → 3 模块用例；非软件活动计划 7 任务 → 3 模块（`max_inline_tasks=3`） |
| 三态就绪：`structure_valid / config_complete / execution_ready` | `workflow_validation.py:414` | 案例 A/B/C |
| 旧任务 → 工作流确定性编译 | `workflow_compiler.py` | `test_workflow_compiler.py` |
| 草稿列表（分页）、保存（CAS）、冻结只读版本、版本列表/详情、导出 | `workflow_service.py`、`repos.py`、`api/workflows.py` | `api/test_workflows.py`；前端清掉本机记忆后自动打开服务端既有草稿（浏览器实测） |
| 导入（重建身份）与恢复（只写草稿行） | 同上 | 6 项新增 API 测试 |
| 计划草案：生成、展开、预览、应用（P2） | `workflow_plan_service.py`、`workflow_plan_builder.py`、`providers/workflow_plan.py` | 17 项 API 测试；deterministic/test/real 三模式，预览不落库，应用才写草稿 |
| 节点配置按 `config_schema` 生成与校验 | `workflow_plan_service.py` 的 `_default_config()` / `_build_draft_node()`、`flowstudio_pm/workflow_plan_prompt.py` | 注册表默认值兜底；缺必需字段逐字段 422；提示词由 `NODE_SPECS` 生成 |
| 能力资源接线 | `backend/app/domain/capabilities.py`、`api/workflows.py`、`workflow_service.py` | 模型/工具/Agent/知识库从配置生成 `resources`；保存、草案、补丁共用同一注册表；`test_capabilities.py` |
| 条件表达式受限语法与引用检查 | `backend/app/domain/expressions.py`、`workflow_validation.py` | 赋值、函数调用、`&&`/`||`、索引在保存前被 `INVALID_NODE_CONFIG` 拒绝；`inputs.<id>`、`spec.<字段>`、`<节点>.<输出字段>` 的未声明引用报 `INVALID_BINDING`，比较两侧类型不相容报 `TYPE_MISMATCH`；裸标识符由第三部分运行期变量池提供，不作静态存在性判断 |
| `modify` 带反馈重生成 | `CreateWorkflowPlanRequest.previous_draft/feedback`、`providers/workflow_plan.py` | 仅 real 生效；其余模式 422 `PLAN_MODE_UNSUPPORTED`；前端可恢复上一版 |
| 数据绑定"上游可达性" | `workflow_validation.py` 的 `_binding_issues()` | 2 项新增用例 |
| Code / HTTP 节点 | `CodeConfig`/`HttpConfig` + 注册表 code/http 规格（`execution_support=DECLARED`） | `test_code_and_http_nodes_validate` 等 |
| 多 Agent / 知识检索节点 | `MultiAgentConfig`/`KnowledgeRetrievalConfig` + 注册表规格（`execution_support=DECLARED`）；`ResourceBinding.kind` 新增 `knowledge` | `test_workflow_validation.py` 的 `MultiAgentAndKnowledgeNodeTest`、`test_capabilities.py`、前端 `workflow-edit.test.mjs` |
| 有界循环节点 | `LoopConfig`（模块体、`times`/`for_each`、轮次 1–50）+ 注册表规格（`execution_support=BUILTIN`）；循环引用计入模块入口，模块内出现 `loop` 报 `MODULE_NESTED` | `test_workflow_validation.py` 的 `LoopNodeTest`、前端 `workflow.test.mjs`；决策见 ADR 014 |
| `application_runtime` 生成路径 | 三个创建/展开请求（语法见 `api.py`）接受 `workflow_type`；类型进入 `workflow_id` 身份，两类草稿并存；前端工具栏可选类型 | `test_workflow_compiler.py`、`api/test_workflows.py`、`api/test_workflow_plans.py`；决策见 ADR 015 |
| 分层生成（骨架 → 类型 → 配置） | `backend/flowstudio_pm/workflow_plan_layers.py`、`providers/workflow_plan.py` | `backend/tests/test_workflow_plan_engine.py`（5 项） |

关键边界（都是**有意**的，不是遗漏）：

- `executor_available` 由执行器注册表（环境变量）驱动，默认无执行器，带 `declared` 节点（`task / llm / agent / multi_agent / tool / knowledge_retrieval / code / http`）的工作流 `execution_ready` 为 `False`；
- 模块只允许一层，`MODULE_NESTED` 是硬错误；
- 资源挂载不参与拓扑、不隐式授权；`CapabilityRef.metadata` 出现凭证字段直接拒绝；
- 客户端提交的 `valid / input_hash / validation_report` 一律忽略，服务端重算。

### 3.5 前端

- 现有工作台：规格表单、任务列表、React Flow 编辑画布（拖动/连线/注释/PNG）、后端工作区、版本与布局、计划包导入导出。
- P1 新增的工作流编辑器：计划版本下拉 → 生成草稿 → 校验 / 保存 / 冻结 / 导出 / 导入 JSON；面包屑下钻模块；右侧检查器；版本列表可打开只读快照、可「恢复为草稿」。现已并入「任务规划 > 工作流」子视图，不再占用独立顶层页签。
- P2 增加「生成草案」：确定性或真实模型生成后先在画布预览，选择「应用为草稿」才落库；放弃则不留记录。预览横幅内有「草案反馈」：勾选「调用模型」后可「按反馈重生成」，并保留上一版供「恢复上一版」。
- 第二轮新增（画布交互）：
  - **多选与批量操作**：选区受控为 `selection: string[]`，支持框选（`Shift` 拖拽）、点选多选（`Ctrl`）；工具栏批量条提供左对齐 / 顶对齐 / 横向排列 / 纵向排列 / 删除选中，坐标写回 `scopeId:nodeId`。
  - **视觉分组**：画布 `ViewportPortal` 渲染分组包围盒（`workflow-layout.ts` 的 `groupFramesOf`），点击外框整组选中；分组只存 `localStorage`（`flowstudio.workflow.groups.v1.{projectId}`），不进工作流定义。
  - **MiniMap**：按节点类型着色，配合既有 `<Controls>` 做画布导航。
  - **浮动节点库**：移除固定 `<select>`，改为画布左上角浮动面板，按注册中心 `category` 分组，点即建节点。
- 第二轮新增（检查器与助手）：
  - 检查器拆成**节点配置 / 输入输出 / 执行策略**三个页签；输入输出支持 `名称:类型` 注解（`parseFieldSpec` + `FIELD_TYPES`），执行策略页给出权限作用域提示（`EXECUTION_PERMISSIONS`）。
  - AI 交互收进可折叠的**独立助手面板**：生成草案、调用模型、按诉求生成建议 / 应用 / 放弃、草案反馈重生成、恢复上一版；画布头部只留确定性动作。
- 前端测试 `npm test` 覆盖 `domain.test.mjs` + `workflow.test.mjs` + `workflow-edit.test.mjs` + `workflow-layout.test.mjs`，共 **63 项**（工作流纯函数 7 项 + 编辑纯函数 29 项 + 布局纯函数 10 项 + 其余领域纯函数）。

### 3.6 持久化

- 17 张表（`backend/app/persistence/tables.py`），P1 新增 `workflows`、`workflow_versions`，P3 新增 `workflow_layouts`，P5 新增 `execution_handoffs`。
- 5 个迁移，最新 `c5d7e9f1a2b3`（`down_revision = 9b2c4d6e8f01`）；启动时自动升级到 head。
- `workflow_versions` 对 `(workflow_id, revision)` 建 `UNIQUE`，冻结版本只追加。

### 3.7 P3 画布编辑

- 画布开启拖拽与连线；节点库从 `GET /node-registry` 读取，新节点按 `NodeSpec.default_config` 与注册表端口初始化；非法端口/自连/重复边在 `canConnect` 里先拦一道，服务端仍按同一规则复核。
- 检查器按 `config_schema` 渲染字段（`required` 加星号），对象数组（如 `agent.tool_refs`）用增删项的列表编辑器，其余复杂字段退回 JSON 文本域；可声明输入端口 `fields`，声明后校验器检查绑定目标字段是否存在，未声明的旧草稿保持宽松。
- 布局独立于定义：`GET/PUT /workflows/{id}/layout` 用独立 CAS，坐标键为 `main:nodeId` / `moduleId:nodeId`；契约为此新增 `LayoutKey`（允许冒号），拖动不递增业务 `revision`。
- 浏览器实测：工具栏新增 LLM 节点并按注册表渲染 `model_ref`/`prompt_template` 必填项；新增 Agent 节点的 `tool_refs` 列表可「添加一项/移除」；孤立节点保存返回 422；写入 `(500,200)` 后刷新仍保持该坐标；布局过期 CAS 返回 409 并有提示；最后一轮控制台无错误（此前偶发的 React Flow 测量错误未复现）。
- 编辑历史（已落地）：`frontend/src/workflow-history.ts` 是纯函数历史栈，上限 50 步，快照同时存定义与坐标；工具栏「撤销/重做」按钮与 `Ctrl+Z` / `Ctrl+Shift+Z` 快捷键。增删节点与连线、改名、改配置、输入字段、锁定、拖动坐标都进历史；同一处连续编辑按合并键归并为一步；服务端整体替换草稿（生成、导入、恢复、应用补丁）后清空历史。
- 连线插入节点（已落地）：选中连线后可插入新节点，拆掉原边并改接为「源 → 新节点 → 目标」；源节点保留原输出端口、目标节点保留原输入端口，新节点用自己的 `inputs[0]`/`outputs[0]`。
- 复制节点（已落地）：新 ID 形如 `<type>-copy-N`，深拷贝配置、复制端口、不复制连线。
- 节点锁定（已落地）：节点契约新增 `locked: bool`（`tech/flowstudio_contracts/workflow_nodes.py`），随草稿持久化。锁定后画布不可拖动、不可删除、检查器不可改名与改配置，涉及锁定节点的连线与插入操作一并拒绝；服务端补丁重放对 `update_node`/`rename_node`/`remove_node`/`replace_node`/`expand_node`/`connect`/`disconnect`/`bind`/`unbind` 一律返回 `PATCH_LOCKED_FIELD`，AI 建议引擎同样拦截并提示改用其他节点。
- 未做：阶段折叠与大型图体验；连线交互在 IDE 内嵌浏览器里无法完整模拟拖拽，前端规则由纯函数测试覆盖（`frontend/tests/workflow-edit.test.mjs` 现有 29 项、`workflow-layout.test.mjs` 10 项）。

### 3.8 P4 局部修改

- `WorkflowPatch` 操作序列：10 类操作（增删节点、改名/改配置、换类型/展开模块、连线/断线、绑定/解绑）在内存副本上逐条重放；单条失败记为 `PATCH_OPERATION_FAILED`，其余操作仍参与预览，但整体不落库。
- `replace_node` 更换节点类型：保留 `node_id` 与名称，端口按注册表重置，连线与绑定不变；`expand_node` 把节点展开成模块子工作流，原节点变成 `subflow`、主画布连线保持不变。
- `remove_node` 必须显式列出相邻控制边与数据/资源绑定 id，否则拒绝；端口与类型仍以节点注册表为准。
- `POST /workflows/{id}/patch/preview` 返回 before/after 计数与缺陷增删，不写库；前端把补丁操作逐条翻译成可读说明（新增/删除/改名/换类型/展开/连线/绑定），应用前可核对；`POST /workflows/{id}/patch` 全量校验通过后一次 CAS 写入，`expected_revision` 过期 409。
- `locked_fields` 有两层：请求级 `WorkflowPatch.locked_fields` 保护本次补丁；节点自身的 `locked_fields` 随草稿持久化（`name` / `config` / `config.<key>`），覆盖时同样 422 `PATCH_LOCKED_FIELD`。节点级 `locked` 标记仍是最强的整体保护。
- 生成侧（P4 收尾）：`POST /workflows/{id}/patch/suggest` 用真实模型按自然语言反馈产出操作序列（`workflow_patch_prompt.py` + `providers/workflow_patch.py`）；引擎做引用存在性检查（ID/端口/重复边/自连/删除连带/`gen-` 新 ID 规则）并最多修复一次，服务端重放复核通过才返回可直接应用的补丁，不落库。REAL 实测：建议 0.9s → 应用成功，见 `evidence/real-patch-suggestion.json`。
- 验收：100 次连续 patch 的 revision 单调递增无丢更新。

### 3.9 P5 执行交接

- `ExecutionRequest` / `ExecutionReceipt` + `GET /execution-capabilities` / `POST /executions` / `GET /workflow-versions/{id}/executions`；交接只登记到 `execution_handoffs`，返回 `run_id` 关联标识，本仓库不执行任务。
- `executor_available` 由 `FLOWSTUDIO_EXECUTOR_AVAILABLE` 与 `FLOWSTUDIO_EXECUTOR_NODE_TYPES` 驱动；默认空注册表，declared 节点版本不可交接。
- 交接前复核冻结版本 `execution_ready`、定义与 `input_hash` 一致、必需输入齐全、数据绑定可解析；未解析引用返回 422 `UNRESOLVED_REFERENCE`。
- 同一版本 + 同一输入幂等（返回同一回执与 `run_id`）；冻结版本与草稿均不被交接修改。
- 前端「执行交接」面板（P5 收尾）：选中冻结版本后展示执行器状态、按 `definition.inputs` 渲染输入框、交接回执与历史记录；`execution_ready=False` 或执行器未配置时按钮禁用。
- 真实后端冒烟：空项目导入内置节点工作流 → 冻结（ready=True）→ 交接 201 → 重复交接返回同一 id → 历史 1 条；迁移升到 `c5d7e9f1a2b3`。

### 3.10 P6 完整案例验收

- 验收脚本 `backend/scripts/p6_acceptance.py`（仅标准库）：规格（评审看板 R1/R2）→ TEST 规划（fixture=diamond）→ deterministic 生成草案 → 应用为草稿 → 人工修改（挂 tool 能力 + patch 重命名，非法删除被拒且整体不落库）→ 冻结 → 执行交接（201 + 幂等）→ 回归演练（保存冲突 409、孤立节点 422、恢复 revision+1、导出/导入身份重算、布局 CAS 409）。
- 每步的命令、状态码与耗时写入 `evidence/p6-acceptance.json`；迁移回退演练：备份数据库到 `evidence/p6-migration-backup.db` → `alembic downgrade 4a7d9c2e5b81`（两张 P3/P5 表删除、业务数据保留）→ `upgrade head`（数据完整）。
- 规划/生成全程 TEST fixture + deterministic 模式，0 次模型调用；全程未手工改 JSON（所有修改经 API）。
- P6 决策：`task` 节点允许挂载 `tool` 能力（执行委托给工具），否则生成的工作流（纯 task 节点）永远 `execution_ready=False`，交接链路走不通；改动点 `workflow_validation.py` 的资源绑定类型白名单，新增测试 `test_task_node_can_mount_tool_to_become_wired`。

## 4. 当前缺失（明确未实现）

| 能力 | 证据 | 归属 |
|---|---|---|
| 真实模型生成的质量与稳定性 | REAL 已用真实密钥实测通过（规划 16s/12 任务、草案 3.1s valid、modify 2.8s、补丁建议 0.9s 并成功应用，证据 `evidence/real-p2-rerun.json`、`evidence/real-workflow-draft.json`、`evidence/real-patch-suggestion.json`）；质量仍依赖单次运行样本 | 长期观察 |
| 真实执行器与运行失败记录 | 本仓库只登记交接并给 `run_id`，不执行任务、不写运行回执 | 第三部分 |
| 运行期变量池的实际取值执行 | 静态可解析性与 `resolve_runtime_bindings` 已落地，真实运行需第三部分提供节点输出 | 第三部分 |
| `loop` 的真实轮次调度 | 只做配置校验（`iterations` 1–50、`for_each` 的 `item_field`）与模块引用检查，注册表标 `builtin`；真正的迭代由第三部分执行器驱动（ADR 014） | 第三部分 |
| 多 Agent 分派与知识库检索的实际调用 | 两类节点只到契约与校验层（`execution_support=declared`），`agent_refs` / `knowledge_ref` 不发起真实调用 | 第三部分 |
| `application_runtime` 的运行期语义（运行输入、审批、重试） | 只实现"类型显式传入 + 参与身份 + 共用同一计划与校验"；运行期专属策略没有定义（ADR 015） | 第三部分 |
| 旧前端页面的人工全量回归 | 2026-12-06 已逐页点检：设计规格表单、任务列表与旧画布（任务索引/添加任务/添加注释/自动布局/导出 PNG）、版本与布局（空态）、本地历史（快照列出与删除）、后端工作区（连接并载入服务端规格）、深色外观、新工作流页签；控制台除测试用失效 planId 的 404 外无错误 | 已完成 |

## 5. 计划复用的模块

| 复用对象 | 复用方式 |
|---|---|
| `tech/flowstudio_contracts` | P2/P4 的新契约继续加在这里，不另建类型来源 |
| `workflow_validation.py` | 生成结果、patch 结果都走同一套纯函数校验，不写第二套规则 |
| `revision` CAS | 保存、冻结、恢复、将来的 patch 共用 |
| `repos.py` 的事务与幂等模式 | 导入/恢复已按此实现，patch 沿用 |
| React Flow 画布与 `workflow.ts` 布局纯函数 | P3 在现有只读画布上开编辑，不换技术栈 |
| `scripts/verify_all.ps1` | 每个阶段结束跑同一门禁 |

## 6. 需要新增的模块

| 模块 | 阶段 | 说明 |
|---|---|---|
| `WorkflowPlanDraft` 契约、展开、预览、应用与 planner（已落地） | P2 | deterministic/test/real 三模式；REAL 已用真实密钥实测并留证据 |
| 画布编辑层（增删节点/连线/绑定，已落地） | P3 | 与校验器共用同一份注册表 |
| `WorkflowPatch` 操作集（服务端已落地） | P4 | `add_node / update_node / remove_node / rename_node / replace_node / expand_node / connect / disconnect / bind / unbind`；重放在 `backend/app/domain/workflow_patch.py` |
| 执行交接契约（`ExecutionRequest` 等） | P5 | 只定义契约，不在本仓库实现执行器 |

## 7. 不确定性

- 折叠阈值（`max_inline_tasks=8`、`max_module_tasks=12`）目前是常量，没有配置项；真实项目多少任务该折叠，需要 P6 的案例数据支撑。
- `ConditionConfig.expression` 已做受限语法解析（拒绝赋值、函数调用、`&&`/`||`、索引），并静态检查 `inputs.<id>` / `spec.<字段>` / `<节点>.<输出字段>` 的引用存在性与比较类型相容；裸标识符仍由第三部分运行期变量池提供，取值是否真实存在只能在运行时判定。
- 模块只有一层。两层以上需要"模块引用模块"的独立契约，当前没有设计。
- 布局不并入工作流定义与冻结版本（ADR 013），但 P3 起按 `workflow_id` 独立入库，独立 CAS；坐标键带作用域前缀，刷新后位置稳定。画布编辑历史已实现（撤销/重做含坐标回滚）；选中连线可直接删除，工具栏提供按依赖重新布局（锁定节点保持原位）。
- 契约操作数 41 是当前值（新增草稿列表入口）；P3 新增布局读写两个入口，P4 新增补丁预览/应用/建议三个入口，P5 新增执行能力/交接/历史三个入口，每加一个入口都要同步 `export_openapi.py` 与 `export_contracts.py --check`，历史文档里的旧数字（19/32/34/36/39/40）已过期。
- 浏览器回归中曾观察到 React Flow 偶发未捕获错误 `TypeError: Cannot read properties of null (reading 'getBoundingClientRect')`。已核对 `@xyflow/system` 源码：异常发生在 `XYPanZoom` / 节点尺寸测量的 DOM 读取路径（库内部实现，`ZoomPane` 初始化前已判空，`nodeElement` 在卸载瞬间可能已被回收）。2026-12-06 用 10 轮「设计规格 ↔ 工作流」快速切换压测未复现；按库内部竞态记录，不写成"控制台 0 错误"，也没有为本仓库的挂载时机增加额外补丁。
- UI 全链路走查（2026-12-06）暴露的两处状态不一致已修：`WorkflowPanel` 首次加载期间没有加载态，`revisions` 未返回时就渲染"暂无服务端计划 / 还没有工作流草稿"，切项目再切回会闪一帧空态；现在用 `booting` 区分"加载中"与"确实没有草稿"，并用 `loadSeq` 让首屏加载结果在用户切换类型/重新生成后失效；类型下拉改为只读 `workflowType`，不再在异步加载期间回跳到旧草稿类型。节点检查器里 `EXECUTOR_NOT_WIRED` 曾同时出现在"校验问题"和"校验警告"，现按 `severity` 拆开。
- 「只有本机记忆能打开草稿」的缺口已补：新增 `GET /projects/{project_id}/workflows`，前端首屏从服务端列表现有草稿并回填本机 `byType`；浏览器实测清掉 `flowstudio.workflow.v1.*` 后仍自动打开服务端既有草稿 `be5794e3…`。重复创建只在列表读取后发生并发时兜底：命中 `DUPLICATE_ID` 再取一次列表并改为打开既有草稿，用户不再停在 422。

## 8. 复现命令与结果

```powershell
cd c:\Users\lbw\Desktop\软件工程\SE-lib-main
./.venv/Scripts/python.exe -m pytest -p no:warnings -q
cd frontend
npx tsc --noEmit
npm test
npm run build
```

| 检查 | 结果 |
|---|---|
| 后端 pytest | 346 passed（`backend/tests` + `backend/tests_pm`；直接运行时 0 跳过，门禁环境下有 1 项按环境跳过） |
| `unittest discover -s backend/tests` | 158 项 OK |
| `tsc --noEmit` | 无输出 |
| 前端 `npm test` | 63 passed（工作流纯函数 7 + 编辑纯函数 29 + 布局纯函数 10 + 其余领域纯函数） |
| `npm run build` | 成功，仅 chunk 体积告警 |
| `npm run test:browser` | 1 通过（计划画布与注释回归；工作流页签与计划区视图切换器同名，测试改用 `.switcher` 限定范围） |
| `export_contracts.py --check` | 契约产物一致：29 个文件 |
| `export_openapi.py` | 契约一致：41 个操作 |
| `scripts/verify_all.ps1` | 12 步全 PASS（python-preflight → backend-pytest → orchestration-unittest → contract-drift → openapi-drift → frontend-build → frontend-domain → browser-standalone → browser-http → http-e2e-test → p0-http-acceptance → restart-verify），证据写入 `evidence/runs/<时间戳>/`（最近一次 `evidence/runs/20261206-162514`） |

> 后端启动需要 `PYTHONPATH` 同时包含 `backend` 与 `tech`，否则 `flowstudio_contracts` 无法导入。Windows 示例：
> `$env:PYTHONPATH="<repo>\backend;<repo>\tech"`。

### 门禁脚本与证据守卫在本轮修掉的四处环境健壮性问题

> 运行方式：脚本未做数字签名，直接 `& scripts/verify_all.ps1` 会被执行策略拒绝。用 PowerShell 时先 `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force`，或 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/verify_all.ps1`。

1. **代理变量大小写重复导致测试服务器起不来**：某些宿主同时注入 `http_proxy` 与 `HTTP_PROXY`，`Start-Process` 复制环境到子进程时用不区分大小写的字典，遇重复键抛 `ArgumentException`，后端从未启动、门禁在 HTTP 阶段超时。`scripts/verify_all.ps1` 新增 `Remove-DuplicateProxyEnv`，在 `Start-TestServer` 前按不区分大小写去重。
2. **venv 查找位置错误**：脚本原先只找 `backend/.venv`，实际虚拟环境建在仓库根 `.venv`，导致回退到系统 Python（依赖不齐）。现按「仓库根 → backend/」顺序取第一个命中的，两者都没有时以仓库根为准（`Bootstrap` 也在同一位置创建）。
3. **非 Git 检出时证据摘要写不出**：`Get-GitValue` 在 `git rev-parse` 失败时把 stderr 抛成异常，`Write-Summary` 整体失败，`evidence/runs/<时间戳>/summary.json` 缺失。现在 git 不可用时返回空串而不是抛错，摘要与 `summary.md` 正常落盘。
4. **证据目录守卫依赖 Git 元数据**：`flowstudio_pm/real_validation.py` 的 `_external_evidence_path()` 原先只靠祖先目录里的 `.git` 标记识别仓库边界，源码分发（无 `.git`）时「证据必须写到仓库外」这条约束会失效。现在额外按项目根目录判定（`_project_root()`），无 Git 元数据时同样拒绝；新增用例 `test_project_root_is_rejected_without_git_marker`。
