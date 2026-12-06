# 工作流架构设计（P0 交付）

> 本文描述第二部分升级后的工作流架构：从计划/规格到可执行交接的完整链路，以及 P1 已落地、P2–P5 预留的边界。
> 字段级契约见 [`NODE_CONTRACTS.md`](NODE_CONTRACTS.md)；实现现状见 [`CURRENT_STATE.md`](CURRENT_STATE.md)。

## 1. 目标链路

```text
设计规格 / 计划书
      │  P0 已有：SpecRevision + PM Agent + PlanRevision
      ▼
任务拆解（Task）
      │  P1 已有：确定性编译；P2 增加模型生成
      ▼
节点类型选择（NodeRegistry）
      ▼
工作流生成（WorkflowDefinition）
      ▼
确定性校验（workflow_validation，三态）
      ▼
可视化画布（React Flow，只读 → P3 可编辑）
      ▼
人工或 AI 修改（P3 编辑 / P4 WorkflowPatch）
      ▼
版本冻结（WorkflowVersion，只追加）
      ▼
执行交接（P5 契约，执行器在第三部分）
```

两条不可跨越的边界：

1. **生成与校验分离**：模型只负责语义（出什么节点、怎么连），结构与规则判断由纯函数校验器完成；模型不判自己是否合格。
2. **定义与执行分离**：本仓库只产出"可交接的定义"，不执行任务。`execution_ready` 只在真实执行器接入后才可能为 `True`。

## 2. 分层

| 层 | 位置 | 职责 | 不做什么 |
|---|---|---|---|
| 契约层 | `tech/flowstudio_contracts/` | Pydantic 模型、节点注册表、错误码、OpenAPI/JSON Schema 声明 | 不写业务规则、不碰数据库 |
| 领域层 | `backend/app/domain/` | 确定性校验、任务→工作流编译 | 不调模型、不读库 |
| 服务层 | `backend/app/application/` | 事务、CAS、幂等、编排多个仓储 | 不拼 HTTP 细节 |
| 接口层 | `backend/app/api/` | 路由、DTO 校验、错误映射、幂等键 | 不内联业务规则 |
| 前端 | `frontend/src/` | 画布、检查器、作用域拆分、确定性布局 | 不复制服务端校验规则 |

依赖方向单向向下：契约 ← 领域 ← 服务 ← 接口。前端只依赖生成的 TypeScript 类型与 HTTP 客户端，不直接读后端代码。

## 3. 领域模型

### 3.1 工作流定义

`WorkflowDefinition` 是**一个整体 JSON**，包含：

| 字段 | 说明 |
|---|---|
| `workflow_id` | 工作流身份；导入时重建，不由客户端指定 |
| `schema_version` | 当前 `1.0` |
| `project_id` / `spec_revision_id` / `plan_revision_id` | 来源引用；导入后可空 |
| `workflow_type` | `software_development`（构建期主线）或 `application_runtime`（Agent 应用的运行视图）；只由创建请求显式指定，参与 `workflow_id` 身份 |
| `nodes` | 十五种类型化节点，`node_id` 在工作流内唯一 |
| `edges` | 控制边，只表达执行顺序与分支路由 |
| `data_bindings` | 上游产出 → 下游输入字段 |
| `resource_bindings` | 模型 / 工具 / Agent / 知识库能力挂载 |
| `modules` | 折叠的子工作流（一层） |
| `inputs` / `outputs` | 工作流级输入与交付物映射 |
| `execution_policy` | 工作流级策略（预留） |
| `revision` | 草稿版本号，同时是 CAS 令牌 |

设计要点：**布局不在定义里**。画布坐标由前端按作用域确定性重算，刷新后位置稳定但不入库；这与"布局无业务效力"的既有决策一致。

### 3.2 模块（子工作流）

`WorkflowModule` 自带 `start` / `end`、内部 `edges`、`data_bindings`、`resource_bindings`、`task_refs`。主画布上的 `subflow` 节点通过 `config.module_id` 指向它。

- 只允许一层：模块内部再出现 `subflow` → `MODULE_NESTED`（硬错误）；
- `module_id` 悬空 → `MODULE_REF_MISSING`；
- 没有入口节点的模块 → `UNREFERENCED_MODULE`（warning，不阻断保存）；
- 模块没有独立版本号与独立校验报告，随所属工作流保存与校验。

### 3.3 三类关系

| 关系 | 语义 | 参与拓扑 | 权限含义 |
|---|---|---|---|
| `ControlEdge` | 执行顺序、分支路由 | 是 | 无 |
| `DataBinding` | 数据从哪来、到哪个输入字段 | **否** | 无 |
| `ResourceBinding` | 挂载模型/工具/Agent/知识库 | **否** | 不隐式授权，权限仍需显式声明 |

把三者分开，是为了避免"连了线就等于拿到数据/权限"的隐式语义。

## 4. 生成路径

### 4.1 P1：确定性编译（已实现）

`compile_workflow(proposal)` / `compile_plan_tasks(tasks)`：

- 任务 → `task` 节点，`node_id` 沿用 `task_id`；
- 依赖 → 控制边（依赖 → 任务）；
- 任务输入 → 数据绑定；交付物 → 输出字段与 `config.deliverables`；
- `start` / `end` 按固定规则补齐；
- 不把普通任务猜成 Agent/LLM，`resource_bindings` 留空；
- 同输入同 `workflow_id`（内容 + 折叠阈值散列）。

规模控制：任务数 ≤ 8 平铺；> 8 按 `stage` 折叠为模块；单阶段 > 12 再切块。折叠只改变主画布粒度，不改变任务语义。

### 4.2 P2：planner + builders（骨架、生成、确认已落地）

```text
SpecRevision ──► planner（骨架）
                  { title, nodes[{id,type,purpose}], edges, declared_outputs, module_plan }
                        │  人工确认（approve / reject / modify）
                        ▼
                 node builders（按 NodeSpec 逐节点生成配置）
                        ▼
                确定性校验 + 最多 1 次修复
                        ▼
                WorkflowDefinition（草稿）
```

已落地：

- `WorkflowPlanDraft` 契约（`tech/flowstudio_contracts/workflow_plan.py`）：节点、连线、声明输出、数据绑定、全局输入与 `module_plan`；
- 生成（`POST /projects/{id}/workflow-plans`）三模式：`deterministic` 复用编译器分组，`test` 读 fixture，`real` 调模型并在契约解析失败时**最多修复 1 次**；
- 展开：`task` 配置与需求引用从计划版本派生；非 task 节点以 `NodeSpec.default_config` 为底座、草案 `config` 覆盖，缺 `config_schema.required` 字段时逐字段 422；`module_plan` 自动生成模块 start/end、模块边、跨模块边与绑定；端口按注册表推断；
- 预览（`preview`）不落库；应用（`apply`）要求校验通过，同一草案只写一次；
- 人工确认三态：应用 / 放弃 / 按反馈重生成（`previous_draft` + `feedback`，仅 real 模式；其余模式 422 `PLAN_MODE_UNSUPPORTED`），前端保留上一版可恢复；
- 同一草案重复展开得到同一 `workflow_id`，可用于"先给人看再落库"。

已接入：REAL 模式用 `DEEPSEEK_API_KEY` 实测过规划、草案生成与按反馈重生成，证据见 `evidence/real-p2-rerun.json` 与 `evidence/real-workflow-draft.json`；质量仍依赖单次运行样本。草案拒绝在主画布直接写 `task`/`subflow` 节点（模块必须走 `module_plan`）。

约束：节点类型只能来自 `NodeRegistry`；主画布只出 `subflow`，模块预算写进 planner 提示词；生成结果先展示草案，人工确认后才落库。详见 `docs/research/WORKFLOW_GENERATION_EVIDENCE.md` 第 4.1 节。

## 5. 校验与三态

`validate_workflow(definition, requirement_ids, executor_available=False)` 是纯函数，主画布与每个模块**分别**校验，缺陷 `path` 用 JSON Pointer（模块内为 `/modules/{index}/...`）。

| 状态 | 判定 |
|---|---|
| `structure_valid` | 无结构类错误（节点类型、端口、边、自连、重复、环、start/end、可达性、死路径、模块引用） |
| `config_complete` | 结构合法且无配置类错误（必需配置、数据绑定字段与上游可达、资源绑定、需求覆盖） |
| `execution_ready` | 前两者成立、能力齐全，且 `executor_available=True` |

`EXECUTOR_NOT_WIRED`、`UNREFERENCED_MODULE` 是 advisory，只能作为 warning 出现。

## 6. 持久化与版本

| 表 | 角色 | 关键约束 |
|---|---|---|
| `workflows` | 可变草稿 | `plan_revision_id` 只记录来源；同一计划重复编译由确定性 `workflow_id` 拦截；`revision` 为 CAS 令牌 |
| `workflow_versions` | 冻结版本 | `(workflow_id, revision)` 唯一；只追加，不更新 |

规则：

- 保存（`PUT`）要求 `expected_revision` 等于当前值，成功 `revision + 1`；节点 `node_id` 与类型不可变；
- 冻结读取草稿当前 `revision`，同版本重复冻结幂等返回；要求 `config_complete = true`；
- 恢复（`POST /workflows/{id}/restore`）校验版本归属、CAS、定义内 `workflow_id`，只写草稿行，冻结版本不变；
- 导入（`POST /projects/{id}/workflows/import`）换新 `uuid4()` 身份、清空 `plan_revision_id`、`revision` 从 1 起、服务端重算校验；
- `input_hash` 与校验报告全部服务端重算，客户端提交值忽略；
- 所有写操作带幂等键，同一键重复提交返回首次结果。

## 7. 前端架构

| 文件 | 职责 |
|---|---|
| `frontend/src/workflow.ts` | 纯函数：作用域拆分、Kahn 分层布局、缺陷归组、摘要（任务按 `task_id` 去重） |
| `frontend/src/workflow-canvas.tsx` | React Flow 画布：十五种节点卡与端口、模块双击下钻、多选、MiniMap、浮动节点库、分组外框 |
| `frontend/src/workflow-panel.tsx` | 计划版本下拉、生成/校验/保存/冻结/导出/导入、面包屑、检查器三标签、批量操作、可折叠 AI 助手、版本列表与恢复 |
| `frontend/src/workflow-edit.ts` | 纯函数：定义结构编辑（节点、连线、绑定、输入输出字段、执行策略） |
| `frontend/src/workflow-history.ts` | 纯函数：编辑历史栈（撤销/重做） |
| `frontend/src/workflow-layout.ts` | 纯函数：作用域坐标、批量排列、分组外框 |
| `frontend/src/api/client.ts` | 工作流 HTTP 客户端（含导入、恢复） |

画布已可编辑（P3）：所有结构编辑都先经前端纯函数构造，再由服务端校验器复核，前端不本地放行非法结构；布局按 `workflow_id` 独立入库（ADR 013），不写入定义。

## 8. 扩展点（不改变现有分层）

| 阶段 | 新增 | 复用 |
|---|---|---|
| P2 | 草案契约、生成、预览、应用与 `modify`（已落地） | `NodeRegistry`、校验器、CAS、幂等 |
| P3 | 画布编辑、输入端口 `fields` 声明（已落地） | 画布、`workflow.ts`、校验器 |
| P4 | `WorkflowPatch` 操作集、差异预览、字段锁定、模型侧补丁建议（已落地） | CAS、校验器、版本表 |
| P5 | 执行交接契约、运行期变量池（服务端已落地） | 冻结版本、`input_hash`、CAS、独立历史表 |

## 9. 非目标

- 不做通用自动化平台：节点语义围绕软件工程任务与模块，不追求 Dify/n8n 的节点数量。
- 不引入 Docker、消息队列、图运行时或额外微服务；保持 Windows 本地单体。
- 不在本仓库实现执行器、沙箱、权限中心。
- 不让模型直接写数据库或绕过校验器。
