# P1 实施报告：工作流核心契约与多类型节点体系

> 依据 `WorkFlow_第二部分升级方案_完整讨论记录.md` 的 P1 提示词实施。
> 本报告只陈述已经写进代码并有测试覆盖的能力；未实现的接口会明确标注为"未实现"。
>
> **阅读提示**：本文是 P1 交付时点的历史快照，其中的「十种节点」「36 个 `IssueCode`」等数量是 P1 结束时的值。此后节点类型已扩充到 15 类（新增 Code / HTTP / 多 Agent / 知识检索 / 有界循环），`IssueCode` 扩充到 44 类（新增分支汇合、类型兼容、执行策略、权限合法性四类检查，以及执行交接 `EXECUTION_NOT_READY`），画布交互也补齐了多选批量、视觉分组、MiniMap 与浮动节点库。当前值以 [`CURRENT_STATE.md`](CURRENT_STATE.md) 与 [`NODE_CONTRACTS.md`](NODE_CONTRACTS.md) 为准。

## 1. 范围

P1 的目标是把"任务集合 + DAG"扩展成能表达执行语义的工作流定义。本次交付覆盖：

- 工作流核心契约（`WorkflowDefinition`）与十种类型化节点（含模块节点 `subflow`）；
- 节点类型注册中心与能力资源注册（凭证隔离）；
- 控制边 / 数据绑定 / 资源绑定三类关系分离；
- 模块化主工作流：按阶段折叠为可下钻的子工作流，主画布不随任务数膨胀；
- 确定性校验器，输出结构、配置、执行就绪三态（主画布与每个模块分别校验）；
- 旧 `TaskProposal` → `WorkflowDefinition` 的确定性转换；
- 契约产物重新生成、三组验收测试（案例 A/B/C）；
- 持久化（`workflows` / `workflow_versions` 两张表 + Alembic 迁移）、仓储与服务层；
- 10 个 HTTP 操作（创建草稿、导入、读取、保存、校验、冻结、版本列表/详情、恢复、导出）；
- 前端「工作流」页签：只读画布、模块下钻、节点检查器、冻结与版本列表。

**不在本次范围**：P2 生成式规划、P3 画布编辑（拖拽连线/删除节点）、P4 `WorkflowPatch`、真实执行器接线（`execution_ready` 恒为 `False`）。

## 2. 新增与修改的文件

| 文件 | 变更 |
|---|---|
| `tech/flowstudio_contracts/workflow_nodes.py` | 新增。工作流定义、十种节点、`WorkflowModule` 子工作流、三类关系、就绪三态与校验报告 |
| `tech/flowstudio_contracts/node_registry.py` | 新增。`NodeSpec`、十类节点规格、`CapabilityRef`、`CapabilityRegistry`、注册表文档 |
| `backend/app/domain/workflow_validation.py` | 新增。确定性校验器与三态判定；主画布与模块按作用域分别校验 |
| `backend/app/domain/workflow_compiler.py` | 新增。任务/计划到工作流的确定性转换；超过阈值按阶段折叠为模块 |
| `tech/flowstudio_contracts/codes.py` | 扩展 `IssueCode`：节点类型、端口、边、可达性、绑定、执行器、模块 15 个缺陷码 |
| `tech/flowstudio_contracts/validation.py` | `EXECUTOR_NOT_WIRED`、`UNREFERENCED_MODULE` 归入 advisory（只能 warning） |
| `tech/flowstudio_contracts/registry.py` | 注册 `node-registry`、`workflow-definition`、`workflow-validation-report` 三个导出 |
| `tech/flowstudio_contracts/__init__.py` | 导出新增契约 |
| `backend/tests/test_workflow_contracts.py` | 新增。注册表与形状约束 |
| `backend/tests/test_workflow_compiler.py` | 新增。旧任务兼容与确定性 |
| `backend/tests/test_workflow_validation.py` | 新增。案例 A/B/C |
| `tech/artifacts/schema/*`、`frontend/src/api/generated/contracts.ts` | 由 `tech/scripts/export_contracts.py` 重新生成 |
| `backend/app/persistence/tables.py` | 新增 `workflows`、`workflow_versions` 两张表（共 15 组） |
| `backend/migrations/versions/4a7d9c2e5b81_workflow_tables.py` | 新增迁移，`down_revision = 7c1d2a9f4b30` |
| `backend/app/persistence/repos.py` | 工作流仓储：建草稿、CAS 保存、冻结版本、版本列表/详情、导出包 |
| `backend/app/application/workflow_service.py` | 服务层：编译、校验、保存、冻结、导出的业务规则 |
| `backend/app/api/workflows.py` | 10 个 HTTP 操作 |
| `tech/flowstudio_contracts/api.py` | 新增工作流 DTO 与操作声明 |
| `frontend/src/workflow.ts` | 新增。作用域拆分、确定性布局、缺陷归组、摘要等纯函数 |
| `frontend/src/workflow-canvas.tsx` | 新增。只读 React Flow 画布、十种节点卡、模块双击下钻 |
| `frontend/src/workflow-panel.tsx` | 新增。「工作流」页签：生成/校验/保存/冻结/导出、面包屑、检查器、版本列表 |
| `backend/tests/api/test_workflows.py` | 新增。19 项 API 验收 |

## 3. 节点体系

十种节点全部登记在 `NODE_SPECS`，字段包括 `type / display_name / category / description / icon_key / config_schema / input_ports / output_ports / default_config / validation_rules / execution_support`。

| 节点 | 输入端口 | 输出端口 | 必需配置 |
|---|---|---|---|
| start | — | `out` | 无 |
| task | `in` | `result` | description、assigned_role、priority、deliverables、acceptance_criteria |
| llm | `in` | `text` | model_ref、prompt_template |
| agent | `in` | `result` | agent_ref、instruction |
| tool | `in` | `data` | tool_ref |
| condition | `in` | `true`、`false` | expression |
| human | `in` | `approved`、`rejected` | prompt |
| merge | `in` | `merged` | strategy |
| subflow | `in` | `result` | module_id、name |
| end | `in` | — | 无 |

`execution_support` 分三档：`builtin`（start/condition/human/merge/loop/subflow/end 由编排器处理）、`declared`（task/llm/agent/multi_agent/tool/knowledge_retrieval/code/http 需要第三部分真实执行器）、`unsupported`（预留）。

### 3.1 模块节点与子工作流

`WorkflowDefinition.modules` 保存子工作流，`WorkflowModule(module_id, name, summary, nodes, edges, data_bindings, resource_bindings, task_refs)` 自带内部 `start` / `end` 与依赖。主画布上的 `subflow` 节点通过 `config.module_id` 指向模块，点击即可下钻查看模块内部节点，不必把上百个任务平铺在一张图上。

约束：

- `subflow.config.module_id` 必须指向已存在的模块（模型层校验，校验器再报 `MODULE_REF_MISSING` 兜底）；
- 模块只允许一层：模块内部再出现 `subflow` 节点记为 `MODULE_NESTED`；
- 模块内部节点 ID 在模块作用域内唯一即可，可与主画布同名（如每个模块都有自己的 `start` / `end`）；
- 模块内的控制边、数据绑定、资源绑定与主画布同规则校验，`path` 前缀为 `/modules/{index}`；
- 没有入口节点的模块记 `UNREFERENCED_MODULE`（warning），不阻断保存。

## 4. 注册中心与能力资源

`CapabilityRef` 只保存 `ref / kind / label / metadata`，`kind` 限定 `model | tool | agent`；`metadata` 中出现 `key / token / secret / password / credential` 字样会直接拒绝，防止凭证写进工作流 JSON。`CapabilityRegistry` 提供进程内登记，`registry_document()` 产出可下发给规划器与画布的注册表文档。

## 5. 三类关系

- 控制边 `ControlEdge(source_node_id, target_node_id, source_port, target_port)`：只表达执行顺序与分支路由。
- 数据绑定 `DataBinding`：来源为 `node_output / spec_field / workflow_input / constant` 四选一，目标是节点的输入字段。
- 资源绑定 `ResourceBinding`：`kind` 限定 model/tool/agent，只挂在 LLM/Agent/Tool 节点上，不参与拓扑，也不隐式授权。

## 6. 校验规则与三态

已实现的确定性检查：

1. 节点类型是否在注册表内（模型层已拒绝未知 `type`，校验器再兜底）；
2. 节点必需配置是否齐全；
3. 连线端点是否存在、端口是否属于该节点类型；
4. 自连接、重复连线；
5. 循环依赖（DFS 定位环上的节点并输出边）；
6. start 数量为 1、end 至少一个；
7. 从 start 的可达性；
8. 到 end 的可达性（执行路径完整）；
9. condition/human 两个分支都要有出口，merge 至少两个上游；
10. 数据绑定：目标节点、上游产出字段、全局输入是否有效；
11. 资源绑定：节点存在、能力已登记、挂载类型匹配；
12. 需求覆盖：`requirement_refs` 未覆盖的需求记为 `REQUIRED_UNCOVERED`（主画布与模块内节点一起统计）；
13. `EXECUTOR_NOT_WIRED`：declared 节点未挂能力引用，只能作草稿（warning），按作用域分别报告 `/nodes` 或 `/modules/{index}`；
14. 模块引用：`subflow` 指向的模块必须存在（`MODULE_REF_MISSING`）；
15. 模块嵌套：模块内部不得再出现 `subflow`（`MODULE_NESTED`）；
16. 模块可达性：模块内同样要求唯一 start、至少一个 end、全节点可达且都能到达 end，缺陷 `path` 落在 `/modules/{index}` 下；
17. `UNREFERENCED_MODULE`：模块没有对应入口节点时提示（warning）。

三态定义：

| 状态 | 含义 | 判定 |
|---|---|---|
| `structure_valid` | 结构与图合法 | 无结构类错误 |
| `config_complete` | 配置与绑定完整、需求覆盖 | 结构合法且无配置类错误 |
| `execution_ready` | 可交给第三部分运行 | 前两者成立、能力齐全，且 `executor_available=True` |

P1 中 `executor_available` 默认 `False`：即使能力引用齐全，带 `declared` 节点的工作流也不会被标记为"可直接运行"，避免把预留契约说成已实现。

缺陷码全部结构化：`{code, severity, path(JSON Pointer), message, task_ids, edges, suggestion}`。

## 7. 旧任务兼容

`compile_workflow(proposal)` 的映射规则：

- 任务 → `task` 节点，`node_id` 沿用 `task_id`；
- `dependencies` → 控制边，方向 `依赖 → 任务`；
- `source_requirement_ids` → `requirement_refs`，交付物 → `outputs[].fields` 与 `config.deliverables`；
- `acceptance_criteria`、`assigned_role`、`priority` 原样保留；
- 任务 `inputs`（`spec` / `task`）→ 数据绑定；
- `start` / `end` 由固定规则补齐；无任务时生成 `start → end`；
- 不会把普通任务改写成 Agent/LLM，`resource_bindings` 留空；
- `workflow_id` 由任务内容、规格版本与折叠阈值散列生成，同输入同 ID。

`compile_plan_tasks(tasks)` 直接从已保存 `PlanRevision` 的任务列表生成，不改动原计划。

### 7.1 规模控制：平铺与折叠

| 条件 | 结果 |
|---|---|
| 任务数 ≤ `max_inline_tasks`（默认 8） | 平铺：`start → 各任务 → end`，与旧行为一致 |
| 任务数 > `max_inline_tasks` | 折叠：`start → 各阶段模块 → end`，任务进入 `modules` |
| 单个阶段任务数 > `max_module_tasks`（默认 12） | 该阶段按任务顺序均分切块，模块 ID 追加 `-1`、`-2`，名称标注 `(1/2)` |

折叠规则：

- 模块按任务列表中 `stage` 首次出现的顺序排列，模块 ID 为 `mod-{stage}`（超长或重名时追加序号/散列，保证满足 Identifier 约束）；
- 模块内 `start` / `end` 由编译器补齐，模块内的依赖保留为控制边；
- 跨模块依赖提升为主画布上「上游模块 → 下游模块」的控制边，并去重；
- 跨模块数据流提升为主画布上的数据绑定：`上游模块.result.交付物 → 下游模块.input`，模块输出字段是其任务交付物 ID 的并集；
- 没有下游依赖的模块连到 `end`，`outputs[].source_node_id` 指向模块节点；
- `subflow` 节点携带 `module_id / name / summary / task_count`，以及该模块的 `task_refs` 与 `requirement_refs`，需求覆盖统计不因折叠而丢失；
- 阈值参与 `workflow_id` 散列：结构不同则 ID 不同，避免同一 ID 对应两种内容。

## 8. 持久化与仓储

| 表 | 用途 | 关键列 |
|---|---|---|
| `workflows` | 可变草稿 | `project_id`、`plan_revision_id`（仅记录来源）、`definition_json`、`revision`、`created_at`、`updated_at` |
| `workflow_versions` | 冻结版本，只追加 | `workflow_id`、`revision`（唯一组合）、`definition_json`、`validation_json`、`name`、`frozen_at` |

- 整个 `WorkflowDefinition` 以 JSON 落库；模块没有独立行与独立版本号，随所属工作流一起保存与校验；
- `revision` 同时是保存与冻结的 CAS 版本号：保存要求 `expected_revision` 等于当前值，成功则 +1；冻结读取草稿当前 `revision`，同一版本重复冻结幂等返回；
- `input_hash` 与完整校验报告由服务端重算后落库，客户端提交的 `valid` / `input_hash` 一律忽略；
- 迁移 `4a7d9c2e5b81` 接在 `7c1d2a9f4b30` 之后，启动时自动升级（`test_alembic_startup.py` 断言两张新表存在）。

## 9. HTTP API

| 操作 | 方法 | 路径 |
|---|---|---|
| 创建草稿 | `POST` | `/api/v1/projects/{project_id}/workflows` |
| 读取草稿 | `GET` | `/api/v1/workflows/{workflow_id}` |
| 保存草稿 | `PUT` | `/api/v1/workflows/{workflow_id}` |
| 校验定义 | `POST` | `/api/v1/workflow-definitions/validate` |
| 冻结版本 | `POST` | `/api/v1/workflows/{workflow_id}/versions` |
| 版本列表 | `GET` | `/api/v1/workflows/{workflow_id}/versions` |
| 版本详情 | `GET` | `/api/v1/workflow-versions/{version_id}` |
| 导出 | `GET` | `/api/v1/workflows/{workflow_id}/export` |
| 导入 | `POST` | `/api/v1/projects/{project_id}/workflows/import` |
| 恢复到草稿 | `POST` | `/api/v1/workflows/{workflow_id}/restore` |

契约操作总数由 19 增至 29，`backend/tools/export_openapi.py` 校验一致。

- 创建草稿从计划版本编译：同一计划版本重复创建命中 `DUPLICATE_ID`（`workflow_id` 由任务内容 + 折叠阈值散列决定）；
- 保存时节点 `node_id` 与节点类型不可变，身份或类型被改写直接 422；定义校验不通过同样 422，并回传缺陷列表；
- 冻结要求 `readiness.config_complete = true`；带 `declared` 节点（task/llm/agent/tool）时 `execution_ready` 恒为 `False`，只能存为草稿。

## 10. 前端工作流页签

- 纯函数层 `workflow.ts`：把定义拆成「主画布 + 每个模块」的独立作用域，按依赖做确定性 Kahn 分层布局（不持久化布局，刷新后位置不变），并把校验缺陷按 `/modules/{i}` 前缀归属到具体作用域与节点；
- 画布 `workflow-canvas.tsx`：只读 React Flow，十种节点卡（含端口 handle），模块节点显示「N 个任务 / 双击进入」；
- 面板 `workflow-panel.tsx`：计划版本下拉 → 生成草稿 → 校验 / 保存 / 冻结 / 导出 / 导入；面包屑显示当前层级；右侧检查器显示端口、配置 JSON、名称编辑与「进入模块」按钮；版本列表可打开只读快照（打开后隐藏名称编辑、禁用保存），并可「恢复为草稿」（走 CAS，版本内容不变）。

浏览器实测（后端 `uvicorn` + 前端 `vite`）走过一遍完整链路：连接后端 → 生成草稿（9 任务折叠为 3 模块、`0 错误 · 3 警告`，警告均为 `EXECUTOR_NOT_WIRED`）→ 双击 `design` 进入子工作流（`start → T01..T03 → end`）→ 冻结为 v1 → 打开 v1 只读视图 → 在只读视图里下钻 `build`（`T04..T06`）。

冒烟过程中修掉两个前端缺陷：

1. `zoomOnDoubleClick` 抢走了模块节点的双击事件（d3-zoom 在渲染层 `stopImmediatePropagation`，React 的 `onNodeDoubleClick` 永远收不到），表现为「双击只放大、不进模块」。画布改为 `zoomOnDoubleClick={false}`，双击下钻恢复；
2. 概览把任务数重复统计：`subflow` 节点自带聚合的 `task_refs`，与模块内的 `task_refs` 相加后 9 个任务显示成 18 个。改为按 `task_id` 去重统计。

## 11. 契约产物

`python tech/scripts/export_contracts.py` 已重新生成：

- `tech/artifacts/schema/node-registry.schema.json`
- `tech/artifacts/schema/workflow-definition.schema.json`
- `tech/artifacts/schema/workflow-validation-report.schema.json`
- 以及 `frontend/src/api/generated/contracts.ts` 中的对应类型

`--check` 通过（28 个文件一致）。

> P2 增量（草案契约、生成、预览、应用、`modify`、按 schema 校验配置）之后为 29 个产物、32 个操作、后端 231 项测试。此后 P3–P6 继续递增；加上多 Agent / 知识检索节点、有界循环与 `application_runtime` 生成路径后，当前为 29 个产物、41 个操作、后端 346 项测试、前端 63 项测试（工作流纯函数 7 + 编辑纯函数 29 + 布局纯函数 10 + 其余领域纯函数）。本文其余数字均为 P1 完成时的快照，已过期，最新值以 `CURRENT_STATE.md` 第 8 节门禁表为准。

## 12. 测试

```
./.venv/Scripts/python.exe -m pytest -p no:warnings
cd frontend && npx tsc --noEmit && npm test && npm run build
```

结果：**211 passed**（后端，原有 131 + 契约与模块化 59 + 工作流 API 19 + 绑定可达性 2）、**24 passed**（前端 node:test，其中工作流纯函数 7 项）、`tsc --noEmit` 无输出、`npm run build` 成功（仅 chunk 体积告警）。新增用例覆盖：

- 案例 A（普通软件项目）：架构/前后端/集成的 4 任务计划编译后 `valid=True`、需求零遗漏、结构一致配置完整、执行未就绪；
- 案例 B（Agent 项目）：LLM + Agent + 工具挂载 + 人工审核，能力齐全时结构/配置通过；未登记能力、挂载类型不匹配会被拒绝；纯内置节点工作流可直接执行就绪；
- 案例 C（非法工作流）：环、未知端口、自连接、重复边、缺失端点、不可达节点、死路径、无效绑定、未覆盖需求、条件分支缺出口、merge 上游不足；
- 模块化用例：9 任务 3 阶段折叠为 `start → 3 模块 → end`；跨阶段依赖生成模块边与跨模块绑定；模块内绑定不外泄；超大阶段按 `max_module_tasks` 分块；模块嵌套/悬空引用/模块内环/模块内无效绑定均定位到 `/modules/{index}`。主画布节点数不随任务数增长（8 任务平铺 10 个节点，9 任务折叠 5 个节点）。
- 工作流 API（`backend/tests/api/test_workflows.py`）：注册表无凭证字段、大计划折叠为三模块、小计划保持平铺、CAS 保存冲突、类型/身份不可变、校验失败 422、冻结需配置完整且同版本幂等、版本列表与详情、导出包、跨项目越权 404；导入重建身份并重算报告（客户端带来的 `validation_report` 不生效）、导入失败 422、未知项目 404；恢复版本 CAS 后 revision+1、版本内容保持只读、旧 revision 恢复 409、跨工作流版本 404。
- 数据绑定可达性：绑定的上游必须通过控制边可达目标（主画布与模块分别计算），"下游引用下游"这类在静态图上合法、执行时拿不到值的绑定会被 `INVALID_BINDING` 拒绝；编译产出的依赖绑定仍判为合法。

### 12.1 生成与局部修改的参考研究

`docs/research/WORKFLOW_GENERATION_EVIDENCE.md` 补齐了升级方案 §4 要求但 P0 阶段未覆盖的三项：Dify 工作流生成器、n8n AI 工作流生成与局部修改、变量引用机制。
三项都读取了源码原文（planner 提示词、节点 builder 拆分、refine 的 `keep/update/add`、n8n 的 `interrupt(approve/reject/modify)` 与 patch 工具集、声明式输出上限、Dify 变量池与沙箱渲染），并给出 P2/P4 的落地设计。
P1 只落地其中成本最低的一条：数据绑定的上游可达性校验；其余属于 P2（生成器）与 P4（`WorkflowPatch`）。

## 13. 已知限制

> 以下是 P1 完成时的清单；每条后面补了当前状态，仍存在的限制与 `CURRENT_STATE.md` 第 4 / 7 节保持一致。

- `ConditionConfig.expression`：P1 时只做长度与字符集约束。**现状已解决**：`backend/app/domain/expressions.py` 提供受限语法解析，赋值、函数调用、`&&`/`||`、索引等在保存前被 `INVALID_NODE_CONFIG` 拒绝；引用变量的存在性与类型相容仍未静态检查（留给第三部分变量池）。
- 编译器不迁移画布布局（`Layout` 仍按 `plan_revision_id` 独立保存），P1 未把布局并入工作流定义。**现状**：ADR 013 维持"不并入"；P3 起工作流布局按 `workflow_id` 独立入库并独立 CAS。
- 模块只支持一层；嵌套模块会被 `MODULE_NESTED` 拒绝，两层以上需要后续版本引入"模块引用模块"的独立契约。**仍是当前决定**。
- 折叠只改变主画布的展示粒度，不改变任务语义；模块按 `stage` 分组、按任务顺序均分切块，不做语义聚类。**仍存在**。
- 模块没有独立版本号与独立校验报告，仍随所属工作流一起保存与校验。**仍存在**。
- 前端画布为只读。**现状已解决**（P3）：支持拖拽、连线、增删节点、复制、插入节点、节点锁定、多选批量操作、撤销/重做；所有编辑仍走服务端校验。
- 数据绑定只做静态检查（字段已声明、来源在目标上游）；目标输入端口的字段名在 P1 时普遍未声明。**现状已解决**（P3）：检查器可声明输入端口 `fields`，声明后校验器检查绑定目标字段是否存在。
- `execution_ready` 恒为 `False`。**现状已解决**（P5）：由执行器注册表（`FLOWSTUDIO_EXECUTOR_AVAILABLE` / `FLOWSTUDIO_EXECUTOR_NODE_TYPES`）驱动，默认空注册表下 `declared` 节点（`task / llm / agent / multi_agent / tool / knowledge_retrieval / code / http`）仍不可交接。

## 14. 下一步

1. **P1 收尾**（已完成）：P0 六份交付文档已落位 `docs/planning-upgrade/`（`CURRENT_STATE / RESEARCH / WORKFLOW_ARCHITECTURE / NODE_CONTRACTS / MIGRATION_PLAN / ROADMAP`），并在 `docs/README.md` 建了入口；仓库已补 MIT `LICENSE`。布局并入版本的问题已决策为"不并入"（ADR 013），P3 开拖拽时按 `workflow_id` 独立存布局。
2. **P2**：按 `docs/research/WORKFLOW_GENERATION_EVIDENCE.md` 第 4.1 节设计 Workflow Planner Agent——planner 只出骨架（`WorkflowPlanDraft`）、节点类型只能来自 `NodeRegistry`、配置按节点类型生成、单次修复上限 1、生成后先给人看计划再构建；规划输出必须遵守模块预算（主画布只出 `subflow`）。**P2 主体已完成**：草案契约、deterministic/test/real 三模式生成、模块化展开、预览与应用、`modify` 反馈重生成、按 `config_schema` 校验节点配置、前端确认与浏览器回归；真实模型已用 `DEEPSEEK_API_KEY` 实测通过（规划/草案/modify/补丁建议，另含非软件规格案例），证据见 `evidence/real-*.json` 与 `ROADMAP.md`。
3. **P3**：画布节点库与拖拽编辑；届时收紧输入端口 `fields` 的绑定校验。
4. **P4**：按同文档第 4.3 节的 patch 操作集实现自然语言局部修改（`expected_revision` CAS + 人工锁定字段 + 差异预览 + 整体回滚）。
