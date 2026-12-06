# 升级路线图 P1–P6（P0 交付）

> 阶段按依赖推进，不预估日历工期。每阶段结束跑同一门禁（第 7 节），未通过的项不得标为完成。
> 现状：P1–P6 全部完成。`docs/development/ROADMAP.md` 描述的是第一部分（P0–P2）的原始阶段，本文是第二部分升级的路线，两者不互相替代。
> 2026-12-06 补充：P1 节点集扩到 15 类（新增多 Agent、知识检索、有界循环），并新增 `application_runtime` 生成路径（ADR 014 / 015）；三者都只到"契约 + 校验 + 生成"，真实执行属第三部分，见 `CURRENT_STATE.md` 第 3.4 节与第 4 节。同日补 `GET /projects/{project_id}/workflows` 草稿列表入口（第 41 个契约操作）、条件表达式引用/类型静态校验，以及执行交接拒绝码 `EXECUTION_NOT_READY`。

## 1. 总览

| 阶段 | 主题 | 状态 | 退出条件（摘要） |
|---|---|---|---|
| P1 | 工作流核心契约与多类型节点 | 已完成 | 节点类型 15 类（含 Code/HTTP、多 Agent、知识检索、有界循环）、模块、三态校验、持久化、41 个契约操作 |
| P2 | Workflow Planner Agent（生成） | 已完成 | 草案契约 + 三模式生成 + 配置按 schema 校验 + modify 反馈，生成结果必须先校验再生效 |
| P3 | 画布编辑 | 已完成 | 拖拽/连线/删节点可用，所有编辑走服务端校验 |
| P4 | `WorkflowPatch` 局部修改 | 已完成 | 操作序列 + CAS + 差异预览 + 整体回滚 |
| P5 | 执行交接 | 已完成（本仓库不执行） | 冻结版本 → 执行请求契约；`execution_ready` 由执行器注册表驱动 |
| P6 | 完整案例验收 | 已完成（TEST/deterministic 模式，0 模型调用） | 一条端到端案例 + 回归与文档收口 |

## 2. P1：工作流核心契约（已完成）

交付：

- `WorkflowDefinition` + 十五种类型化节点 + `WorkflowModule` + 三类关系；
- `NodeRegistry`（15 类节点、无凭证能力登记）；
- 显式 `workflow_type`：构建期与运行期工作流共用同一编译器，类型参与身份（ADR 015）；
- 确定性校验器与 44 个 `IssueCode`（含执行交接专用 `EXECUTION_NOT_READY`）；
- `TaskProposal → WorkflowDefinition` 确定性编译，超阈值按阶段折叠；
- `workflows` / `workflow_versions` 两张表 + 迁移 `4a7d9c2e5b81`；
- 10 个 HTTP 操作（含导入、恢复）；
- 前端只读工作流页签、模块下钻、版本列表。

验收（已通过）：

- [x] 后端 223 passed；前端 24 passed；`tsc --noEmit` 无输出；`npm run build` 成功（P1 完成时为 211）
- [x] 契约产物 29 个一致；OpenAPI 32 个操作一致（P1 完成时为 28/29）
- [x] 案例 A/B/C 与模块化用例覆盖
- [x] 导入/恢复/保存/冻结的 CAS 与幂等
- [x] 浏览器冒烟：生成 → 下钻 → 冻结 → 只读快照 → 恢复 → 导入

遗留（不属于 P1 缺陷）：

- 输入端口字段级校验、`execution_ready` 恒 `False`、画布只读，分别由 P3/P5 解决。

## 3. P2：Workflow Planner Agent

目标：让模型生成**骨架**，配置按节点类型生成，结果先给人看再落库。

状态：**已完成**。草案契约、三模式生成（deterministic / test / real）、模块化展开、预览、应用与前端确认流程均已落地（17 项 API 测试）；非 task 节点配置以 `NodeSpec.default_config` 为底座并按 `config_schema.required` 逐字段报错；`modify`（带反馈重生成）只在 real 模式生效，前端保留上一版可恢复。真实模型已用 `DEEPSEEK_API_KEY` 实测：REAL 规划（`evidence/real-p2-rerun.json`，基线 12 任务 16s、变更追问 NEEDS_INPUT、粒度对比 12→11）、REAL 工作流草案生成并落库（`evidence/real-workflow-draft.json`，14 任务 → 8 节点 valid=True）、REAL 按反馈重生成（2.8s，valid=True，结构按反馈调整）；2026-12-06 另测非软件规格「社区读书会系列活动」REAL 规划 7 任务（standard 预算内、R1–R5 全覆盖、无软件术语），确定性编译为 3 模块的主画布并成功落库。

### 3.1 任务

1. 契约：`WorkflowPlanDraft`（已完成，见 `tech/flowstudio_contracts/workflow_plan.py`）

   ```text
   { title, rationale,
     inputs[WorkflowInput],
     nodes[{ node_id, node_type, name, purpose, task_refs[], requirement_refs[], config? }],
     edges[{ source_node_id, target_node_id, source_port?, target_port? }],
     data_bindings[DataBinding],
     declared_outputs{ node_id: [field] } }
   ```

   约束：`node_type` 必须来自 `NodeRegistry`；`declared_outputs` 只能落在有输出端口的节点上；`task` 节点配置由计划版本派生，草案不能覆盖。
2. 预览入口（已完成）：`POST /api/v1/projects/{project_id}/workflow-plan-drafts/preview`，展开草案、推断端口、跑确定性校验，返回 `{draft, definition, validation_report}`，不落库。
3. 模型 planner：新增生成入口（如 `POST /projects/{id}/workflow-plans`），按 `instruction` 产出草案；未接线前不得用固定节点冒充生成结果。
4. 应用草案：确认后把 `WorkflowPlanDraft` 展开成 `WorkflowDefinition` 并保存为草稿（复用现有保存与 CAS；草案本身不写 `workflows` 表）。
5. 有界修复：解析失败或校验失败最多重试 1 次，仍失败返回结构化原因，不无限循环。
6. 人工确认（已完成）：`approve / reject / modify` 三态；`modify` 带 `previous_draft` + `feedback` 重新生成，仅 real 模式支持（其余模式 422 `PLAN_MODE_UNSUPPORTED`），前端保留上一版供对比与恢复。
7. 提示词（已完成）：模块预算、需求覆盖、节点类型白名单、`declared_outputs` 上限写进约束；节点指南由 `NodeRegistry.config_schema.required` 生成，不另写一份。
8. 分层生成（已完成）：REAL 模式按「任务骨架与依赖 → 选节点类型 → 填配置」三次调用推进（`backend/flowstudio_pm/workflow_plan_layers.py`），每层最多修复一次；展开后校验不通过再做一次定点修复，只改被点名的节点与边。提示词要求 code/http 只在规格明确要求时使用。

### 3.2 验收

- [x] 草案可展开：`task` 配置派生、端口推断、绑定生成、模块化展开，返回定义与校验报告
- [x] 未知任务引用、跨项目计划、多端口未指定、模块冲突在展开阶段被 422 拒绝
- [x] 预览不写库（测试断言按返回的 `workflow_id` 读取为 404）
- [x] 应用草案：校验通过才落库；同一份草案重复应用幂等返回既有草稿，同一计划版本同类型已有另一份草稿时用新草案覆盖（沿用草稿 ID 与冻结版本历史）
- [x] 确定性生成结果稳定（同一草案同一 `workflow_id`）；模型生成的非确定性尚未记录
- [x] 解析失败最多修复 1 次（代码路径），传输失败不重试
- [x] 非 task 节点配置：注册表默认值兜底，缺必需字段时逐字段 422（`/draft/nodes/{i}/config/{field}`），提示词由注册表生成
- [x] `modify`：带 `previous_draft` + `feedback` 重生成，非 real 模式 422 `PLAN_MODE_UNSUPPORTED`
- [x] 案例 A 由真实模型产出与编译器等价的结构（节点集合允许不同，但校验全绿）：REAL 草案 8 节点 `valid=True`，见 `evidence/real-workflow-draft.json`
- [x] TEST fixture 路径有测试；无密钥 REAL 返回 `MODEL_FAILED`（消息为 `MODEL_AUTH`）
- [x] REAL 路径用真实密钥跑通并记录 usage / 修复次数：`evidence/real-p2-rerun.json`（attempt_count=1，usage 已记录）、`evidence/real-workflow-draft.json`（规划 15.2s、草案 3.1s、modify 2.8s，0 次修复）
- [x] 前端「生成草案 / 预览 / 应用 / 放弃」浏览器回归：9 任务计划折叠为 3 模块（`module_plan` 3 项、主画布 5 节点），应用后落库 `revision=1` 且校验通过，再次生成后放弃不产生新记录，`/workflow-plans` 与 `/apply` 均 2xx；同时观察到 React Flow 偶发内部 `TypeError: ... getBoundingClientRect`（见 `CURRENT_STATE.md` 第 7 节，未复现、不影响流程）

### 3.3 不在范围

- 不做执行；不做画布编辑；不实现 patch。

## 4. P3：画布编辑

目标：把只读画布变成可编辑，并让编辑受服务端约束。

### 4.1 任务

1. 开启 `nodesDraggable` / `nodesConnectable`，节点位置仍是本地状态，不写入定义；
2. 节点库：从 `GET /node-registry` 读取 15 类节点，拖入画布时按 `default_config` 初始化；
3. 连线：端口来自注册表，非法端口在拖拽时即禁止；提交前仍由服务端复核；
4. 节点配置器：按 `NodeSpec.config_schema` 渲染表单，复杂字段（deliverables、tool_refs）用列表编辑器；
5. 输入端口 `fields` 声明：节点配置器允许声明输入字段，校验器开始检查"绑定目标字段是否存在"；
6. 保存走现有 `PUT`（CAS），冲突时提示重新加载，不静默覆盖。

### 4.2 验收

- [x] 增删节点、连线、改配置后保存成功，刷新后结构不变（位置按 ADR 013 单独存布局）：增节点/配置编辑与 CAS 保存由浏览器与 API 测试覆盖；孤立节点保存按预期返回 422 `UNREACHABLE_NODE`/`DEAD_END_PATH`
- [x] 非法端口、自连、重复边在前端 `canConnect` 被阻止；绕过前端提交时服务端校验报告含 `EDGE_PORT_UNKNOWN`/`SELF_EDGE`/`DUPLICATE_EDGE`，保存返回 422
- [x] 保存冲突（`expected_revision` 过期）返回 409；布局冲突提示「布局已在别处更新，已载入最新布局」
- [x] 布局独立入库但不并入定义/冻结版本，刷新后节点位置稳定（浏览器实测：写入 `main:mod-build=(500,200)` 后刷新仍为该坐标）
- [x] 模块内编辑与主画布编辑共用 `scopeId` 纯函数，缺陷 `path` 由服务端按同一层级计算并有断言
- 选中边后可用工具栏「删除连线」按钮或 Delete 键删除（`workflow-canvas.tsx` 的 `onEdgeClick` + `workflow-panel.tsx` 的 `removeEdges`）；连线拖拽在 IDE 内嵌浏览器里无法完整模拟，前端规则由纯函数测试覆盖。
- [x] 撤销/重做：纯函数历史栈（上限 50 步，快照含定义与坐标），工具栏按钮 + `Ctrl+Z` / `Ctrl+Shift+Z`；同一处连续编辑合并为一步。
- [x] 在连线上插入节点：拆掉原边，改接为「源 → 新节点 → 目标」，端口归属固定。
- [x] 复制节点：新 ID `<type>-copy-N`，深拷贝配置、复制端口、不复制连线。
- [x] 节点锁定：节点契约新增 `locked`，随草稿持久化；锁定后不可拖动、删除、改名、改配置，服务端补丁重放同步拒绝。
- [x] 多选与批量操作：选区受控为 `selection: string[]`，`Shift` 框选、`Ctrl` 点选多选；批量条提供左对齐 / 顶对齐 / 横向排列 / 纵向排列 / 删除选中，坐标按 `scopeId:nodeId` 一次性写回。
- [x] 视觉分组：分组外框由 `workflow-layout.ts` 的 `groupFramesOf` 纯函数按成员坐标算出，点击外框整组选中；分组只存 `localStorage`，不进工作流定义。
- [x] 小地图与浮动节点库：画布加 MiniMap（按节点类型着色），节点库由固定下拉改为浮动选择器（按注册中心分类分组）。
- [x] 检查器三标签：节点配置 / 输入输出（支持 `名称:类型`）/ 执行策略（超时、重试、预算、权限、验收条件）。

### 4.3 决策点（已决定）

布局**不并入**工作流定义与冻结版本，见 ADR 013。P3 开启拖拽后，按 `workflow_id` 新增独立布局存储（独立 CAS，与计划布局 `layouts` 同构）；冻结版本只冻结业务内容，如需"还原他人画布"，以 `version_id` 为键存旁路布局。理由：定义整体 JSON 落库且 `revision` 兼作 CAS，坐标进入定义会让拖动触发业务版本递增与校验重算，并淹没版本 diff。

## 5. P4：`WorkflowPatch` 局部修改

目标：自然语言修改产出**操作序列**，而不是重写整图。

### 5.1 操作集

| 操作 | 约束 |
|---|---|
| `add_node` | 作用域 `main` / `module:{id}`；类型必须在注册表 |
| `update_node` | 只改名称与配置；禁止改 `node_id`、`type` |
| `remove_node` | 必须显式列出连带删除的边/绑定，否则拒绝 |
| `replace_node` | 保留 `node_id` 与名称，按注册表重置端口；连线与绑定不变 |
| `expand_node` | 把节点展开为模块子工作流，原节点变 `subflow`，主画布连线不变 |
| `connect` / `disconnect` | 端口必须存在 |
| `bind` / `unbind` | 数据/资源绑定分开 |
| `rename_node` | 复用现有改名逻辑 |

### 5.2 任务

1. 契约：`WorkflowPatch { workflow_id, expected_revision, operations[], rationale }`；
2. 服务端在内存副本上重放操作 → 全量校验 → 通过后一次性写入；任一操作失败整体回滚；
3. 差异预览：应用前返回 `before/after` 摘要（节点数、边数、缺陷变化）；
4. 字段锁定：`locked_fields[{node_id, field}]` 不可被 patch 覆盖；
5. 生成侧：模型输出操作序列，单次修复上限 1，操作必须引用已存在的 ID。

### 5.3 验收

- [x] 每个操作独立可校验，失败记为 `PATCH_OPERATION_FAILED` 且不落库；其余操作仍会在预览中显示结果
- [x] `expected_revision` 不符返回 409 REVISION_CONFLICT
- [x] 锁定字段被覆盖时返回 422 + `PATCH_LOCKED_FIELD`
- [x] 差异预览的 before/after 节点/边/绑定/缺陷计数与实际应用一致
- [x] 100 次连续 patch 后 `revision` 单调递增，无丢更新
- 生成侧已完成：`POST /workflows/{id}/patch/suggest` 让模型按自然语言反馈输出操作序列（最多修复一次），引擎做引用存在性检查，服务端重放复核通过才返回；REAL 实测见 `evidence/real-patch-suggestion.json`。请求级锁定仍按本次补丁生效；节点级 `locked_fields` 已随草稿持久化（见 4.2），与节点 `locked` 标记一起拦截 `PATCH_LOCKED_FIELD`。

## 6. P5：执行交接

目标：把冻结版本交给第三部分，本仓库不实现执行器。

### 6.1 任务

1. 契约：`ExecutionRequest`（冻结版本 ID、输入、预算、权限）与 `ExecutionReceipt`（接受/拒绝、运行 ID）；
2. `executor_available` 由执行器注册表驱动，不再写死 `False`；
3. 运行期变量池与"未解析引用"错误码，消费 `DataBinding`；
4. 执行历史独立存储，不写入 `WorkflowDefinition`；
5. 交接前复核 `input_hash` 与冻结版本一致。

### 6.2 验收

- [x] 只有 `execution_ready=True` 的冻结版本可交接；默认注册表无执行器，declared 节点版本仍不可交接
- [x] 运行期变量池消费 `DataBinding`，缺引用返回 422 `UNRESOLVED_REFERENCE`，不静默传空
- [x] 交接幂等：同一版本 + 同一输入只接受一次，返回同一回执与 `run_id`
- [x] 交接只写独立 `execution_handoffs` 表，冻结版本与草稿均不变更；本仓库不执行任务，故不存在执行失败写回版本
- 未做：真正执行器与运行失败记录（属于第三部分）；本仓库只提供 `run_id` 关联标识。

## 7. P6：完整案例验收

目标：一条真实案例走完全链路，并收口文档与证据。

### 7.1 任务

1. 选一个真实软件项目规格，走"规格 → 生成 → 人工修改 → 冻结 → 交接"；
2. 记录每步耗时、模型调用次数、修复次数、人工修改量；
3. 回归：旧页面 + 新页签 + 导入导出 + 回退脚本；
4. 文档收口：`CURRENT_STATE.md` 更新为最终状态，`P1_IMPLEMENTATION_REPORT.md` 标注过期数字；
5. 证据归档到 `evidence/`。

### 7.2 验收

- [x] 案例全程无手工改 JSON（所有修改经 API：能力挂载保存与 patch 重命名）
- [x] 每个阶段的产物可复现（`backend/scripts/p6_acceptance.py` 逐步记录命令、状态码与耗时到 `evidence/p6-acceptance.json`）
- [x] 至少一次保存冲突、一次校验失败、一次恢复，均有可读错误（另有非法 patch、布局 CAS 冲突）
- [x] 迁移回退脚本演练通过（备份 `evidence/p6-migration-backup.db` → `alembic downgrade 4a7d9c2e5b81` → `upgrade head`，业务数据完整）

P6 决策：`task` 节点允许挂载 `tool` 能力，否则生成的工作流（纯 task 节点）永远无法 `execution_ready`，交接链路走不通。案例使用 TEST 规划 + deterministic 生成，未调用真实模型；真实模型实测已在 P2 收口时补齐（见 `evidence/real-p2-rerun.json` 与 `evidence/real-workflow-draft.json`）。

## 8. 统一门禁

```powershell
cd c:\Users\lbw\Desktop\软件工程\SE-lib-main
./.venv/Scripts/python.exe -m pytest -p no:warnings -q
./.venv/Scripts/python.exe tech/scripts/export_contracts.py --check
./.venv/Scripts/python.exe backend/tools/export_openapi.py
cd frontend
npx tsc --noEmit
npm test
npm run build
```

改契约后必须先跑两个导出脚本，再跑测试；否则生成类型与契约会漂移。

## 9. 依赖与风险

| 依赖 | 说明 |
|---|---|
| P2 → P3 | 生成器产出的草案需要画布确认与微调，P3 之前只能靠检查器 |
| P3 → P4 | patch 的端口/字段校验依赖 P3 的 `fields` 声明 |
| P4 → P5 | 执行交接要求结构稳定，patch 是最后一道结构变更入口 |
| P5 → P6 | 没有执行器就无法验收"交接"，P6 至少需要 P5 的契约与 mock |

主要风险：

- 生成器把任意领域（软件、活动、研究、运营等）的任务退化成通用自动化节点 → 用注册表白名单 + 需求覆盖测试兜底；
- patch 覆盖人工修改 → 字段锁定 + 差异预览 + CAS；
- 契约数字持续漂移（操作数、缺陷码、测试数）→ 文档只写"由脚本校验的真实数字"，并在每次契约变更后同步。
