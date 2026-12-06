# 节点与连线数据契约（P0 交付）

> 唯一来源：`tech/flowstudio_contracts/workflow_nodes.py`（节点与关系）、`node_registry.py`（注册表）、`codes.py`（缺陷码）。
> 本文是给人读的对照表；字段名、枚举值、长度上限以代码与生成的 JSON Schema 为准。

## 1. 通用约束

| 类型 | 约束 |
|---|---|
| `Identifier` | 1–64 字符，`^[A-Za-z][A-Za-z0-9_-]*$`，先 trim |
| `ShortText` | 1–120 字符 |
| `BodyText` | 1–2000 字符 |
| `LongText` | 1–4000 字符 |
| `RawText` | 0–12000 字符，不参与 trim 语义 |
| 控制字符 | 除 Tab / LF / CR 外一律拒绝 |
| 规模 | 节点 ≤ 100（`MAX_TASKS`）、边 ≤ 1000（`MAX_EDGES`）、绑定 ≤ 1000、模块 ≤ 200、每个节点引用 ≤ 200 |

所有节点共享 `_NodeBase` 字段：

| 字段 | 说明 |
|---|---|
| `node_id` | 作用域内唯一；主画布与模块各自唯一，模块内可与主画布同名 |
| `type` | 十五种枚举之一，见下表 |
| `name` | 显示名，可修改 |
| `task_refs` | 关联的旧任务 ID，保留追溯 |
| `requirement_refs` | 覆盖的需求 ID，参与 `REQUIRED_UNCOVERED` 统计 |
| `inputs` / `outputs` | `Port{port, fields[]}`；`fields` 声明该端口可用的字段名 |
| `execution_policy` | `timeout_s`、`retry(0–5)`、`permission[]`、`budget_tokens` |

## 2. 节点类型

| `type` | 显示名 | 输入端口 | 输出端口 | 必需配置 | 执行支持 |
|---|---|---|---|---|---|
| `start` | 开始 | — | `out` | 无 | builtin |
| `task` | 工程任务 | `in` | `result` | `description`、`assigned_role`、`priority`、`deliverables`、`acceptance_criteria` | declared |
| `llm` | LLM | `in` | `text` | `model_ref`、`prompt_template` | declared |
| `agent` | Agent | `in` | `result` | `agent_ref`、`instruction` | declared |
| `multi_agent` | 多 Agent | `in` | `result` | `instruction`、`agent_refs` | declared |
| `tool` | 工具 | `in` | `data` | `tool_ref` | declared |
| `knowledge_retrieval` | 知识检索 | `in` | `data` | `knowledge_ref`、`query_template` | declared |
| `code` | 代码 | `in` | `result` | `language`、`source` | declared |
| `http` | HTTP 请求 | `in` | `result` | `method`、`url` | declared |
| `condition` | 条件分支 | `in` | `true`、`false` | `expression` | builtin |
| `human` | 人工节点 | `in` | `approved`、`rejected` | `prompt` | builtin |
| `merge` | 汇合 | `in` | `merged` | `strategy` | builtin |
| `loop` | 循环 | `in` | `result` | `module_id` | builtin |
| `subflow` | 模块 | `in` | `result` | `module_id`、`name` | builtin |
| `end` | 结束 | `in` | — | 无 | builtin |

`execution_support`：

- `builtin`：结构语义由编排器/校验器处理，不需要外部执行器；
- `declared`：需要第三部分的真实执行器；在接入前 `execution_ready` 恒为 `False`；
- `unsupported`：预留位，当前没有节点使用。

全部 15 类节点均已登记；未出现在注册表中的类型（例如未来的并行节点）仍属于扩展位，不能使用。planner 不生成 `subflow` 与 `loop`，两者由展开器或人工在画布上添加。

## 3. 各节点配置

### 3.1 start

```text
StartConfig { inputs: WorkflowInput[] }
WorkflowInput { id, name, kind: "spec_revision" | "parameter", required = true }
```

`start` 有且只有一个；`inputs` 是全局输入白名单，数据绑定 `workflow_input` 只能引用这里声明过的 `id`。

### 3.2 task

```text
TaskConfig {
  description: LongText,
  assigned_role: Identifier,
  priority: "high" | "medium" | "low",
  deliverables: Deliverable[1..30],
  acceptance_criteria: BodyText[1..30]
}
```

沿用旧 `TaskProposal` 的工程语义。`assigned_role` 只是建议角色，不等于真实执行器；`deliverables` 的 ID 会成为该节点 `outputs[].fields` 的来源。

### 3.3 llm

```text
LLMConfig {
  model_ref: Identifier,
  system_prompt: RawText = "",
  prompt_template: BodyText,
  output_schema: object | null,
  generation_parameters: object = {},
  timeout_s: number | null (>0)
}
```

单次或明确限定的推理，不承担自主工具选择。`model_ref` 必须是已登记能力。

### 3.4 agent

```text
AgentConfig {
  agent_ref: Identifier,
  model_ref: Identifier | null,
  instruction: BodyText,
  tool_refs: Identifier[] = [],
  max_iterations: int 1..50 = 10,
  token_budget: int | null (>0),
  timeout_s: number | null (>0),
  permission_policy: Identifier[] = [],
  expected_outputs: Identifier[] = []
}
```

工具只引用已登记能力；权限与预算必须显式声明；`tool_refs` 不参与拓扑，也不隐式授权。

### 3.5 tool

```text
ToolConfig {
  tool_ref: Identifier,
  argument_bindings: object = {},
  output_schema: object | null,
  timeout_s: number | null (>0),
  retry_policy: object | null
}
```

不允许以任意字符串调用未登记工具。

### 3.6 condition

```text
ConditionConfig { expression: string(1..500), label: ShortText | null }
```

`expression` 只有长度与字符集约束，**没有解析器**；校验只保证 `true` / `false` 两个分支都有出口，不判断表达式语义。

### 3.7 human

```text
HumanConfig { prompt: BodyText, options: ShortText[0..10] = [] }
```

`approved` / `rejected` 两个分支都必须有后续路径。

### 3.8 merge

```text
MergeConfig { strategy: "all" | "any" | "first_success" }
```

至少两个上游；策略需说明成功、失败与跳过分支的处理方式。

### 3.9 subflow

```text
SubflowConfig { module_id: Identifier, name: ShortText, summary: string = "", task_count: int ≥0 = 0 }
```

`module_id` 必须指向 `modules` 中已存在的模块；模块内不得再出现 `subflow`。

### 3.10 end

```text
EndConfig { outputs: WorkflowOutput[] }
WorkflowOutput { id, name, source_node_id, source_field }
```

至少一个 `end`；所有执行路径都要能到达 `end`。

### 3.11 multi_agent

```text
MultiAgentConfig {
  instruction: BodyText,
  agent_refs: Identifier[1..100],
  coordinator_ref: Identifier | null,
  max_rounds: int 1..20 = 3,
  token_budget: int | null (>0),
  expected_outputs: Identifier[] = []
}
```

协调者把目标分派给一组已登记 Agent；`agent_refs` 至少一个，轮次与预算有上限。实际调度由第三部分执行器实现。

### 3.12 knowledge_retrieval

```text
KnowledgeRetrievalConfig {
  knowledge_ref: Identifier,
  query_template: BodyText,
  top_k: int 1..50 = 5,
  output_schema: object | null,
  timeout_s: number | null (>0)
}
```

`knowledge_ref` 必须指向已登记的知识库能力；`top_k` 有上限，避免一次取回过多内容；凭证与索引细节不进入工作流 JSON。

### 3.13 loop

```text
LoopConfig {
  module_id: Identifier,
  mode: "times" | "for_each" = "times",
  iterations: int 1..50 = 3,
  item_field: ShortText | null
}
```

循环体是一个已存在的模块，节点自身只有 `in → result`，**不产生图上的回边**（ADR 014）。`times` 按 `iterations` 重复；`for_each` 从输入字段 `item_field` 读取集合逐项执行，缺该字段时报 `INVALID_NODE_CONFIG`（路径 `.../config/item_field`）。模块内不得再放 `loop` 或 `subflow`，否则 `MODULE_NESTED`。真实轮次调度属于第三部分执行器。

## 4. 控制边

```text
ControlEdge { source_node_id, target_node_id, source_port, target_port }
```

- 端点必须存在（`EDGE_ENDPOINT_MISSING`）；
- `source_port` 必须属于源节点类型的输出端口，`target_port` 必须属于目标节点类型的输入端口（`EDGE_PORT_UNKNOWN`）；
- 不允许自连（`SELF_EDGE`）、重复边（`DUPLICATE_EDGE`）、环（`CYCLE`）；
- 只有控制边参与拓扑；数据与资源绑定不参与。

## 5. 数据绑定

```text
DataBinding { binding_id, source: DataSourceRef, target: { node_id, field } }

DataSourceRef =
  | { kind: "node_output", node_id, field }
  | { kind: "spec_field", pointer: string(1..200) }
  | { kind: "workflow_input", input_id }
  | { kind: "constant", value: RawText }
```

校验规则（`_binding_issues()`）：

| 情况 | 缺陷 |
|---|---|
| 目标节点不存在 | `INVALID_BINDING` |
| `node_output` 的来源节点不存在 | `INVALID_BINDING` |
| 来源字段不在 `producer.outputs[].fields` | `INVALID_BINDING` |
| 来源节点不在目标节点的控制边上游 | `INVALID_BINDING` |
| `workflow_input` 未在 `start.inputs` 声明 | `INVALID_BINDING` |

"上游可达"用控制边做 BFS，主画布与每个模块分别计算，避免跨作用域误判。

目标输入端口**声明了 `fields` 时**，绑定目标必须是其中之一；端口尚未声明字段的旧草稿保持宽松，避免整图无法保存。

## 6. 资源绑定

```text
ResourceBinding { binding_id, node_id, kind: "model" | "tool" | "agent" | "knowledge", ref }
```

- 允许的挂载组合（与前后端白名单一致）：

| `kind` | 可挂节点类型 |
|---|---|
| `model` | `llm`、`agent` |
| `tool` | `agent`、`tool`、`task`（`task` 挂 `tool`，表示执行委托给工具，P6 起生效） |
| `agent` | `agent`、`multi_agent` |
| `knowledge` | `knowledge_retrieval` |

- `ref` 必须已在 `CapabilityRegistry` 登记；
- `kind` 必须与挂载节点的类型匹配；
- 不参与拓扑、不隐式授权；
- `CapabilityRef.metadata` 出现 `key / token / secret / password / credential` 直接拒绝。

## 7. 模块

```text
WorkflowModule {
  module_id, name, summary,
  nodes[1..100], edges, data_bindings, resource_bindings, task_refs
}
```

- 模块自带 `start` / `end`，内部规则与主画布相同；
- 只允许一层；模块内出现 `subflow` 或 `loop`（两者都会引用模块）时报 `MODULE_NESTED`，为硬错误；
- `loop` 的 `module_id` 与 `subflow` 一样计入"模块是否被引用"，循环体模块不会再被报 `UNREFERENCED_MODULE`；
- 模块内 `node_id` / `binding_id` 在模块内唯一；
- 缺陷 `path` 为 `/modules/{index}/...`；
- 模块没有独立版本号，随工作流保存。

## 8. 缺陷码与就绪三态

44 个 `IssueCode` 中，P1 新增 15 个、第二轮补强 4 个（`BRANCH_MERGE_MISMATCH`、`TYPE_MISMATCH`、`INVALID_EXECUTION_POLICY`、`UNKNOWN_PERMISSION`）、执行交接新增 1 个（`EXECUTION_NOT_READY`）；工作流校验实际会用到 20 个（另有原有的 `CYCLE`，环检测复用旧码）：

| 分组 | 缺陷码 |
|---|---|
| 结构 | `UNKNOWN_NODE_TYPE`、`EDGE_ENDPOINT_MISSING`、`EDGE_PORT_UNKNOWN`、`DUPLICATE_EDGE`、`SELF_EDGE`、`CYCLE`（原有）、`UNREACHABLE_NODE`、`DEAD_END_PATH`、`NODE_COUNT`、`BRANCH_MERGE_MISMATCH` |
| 配置 | `INVALID_NODE_CONFIG`、`INVALID_BINDING`、`INVALID_RESOURCE_BINDING`、`EXECUTOR_NOT_WIRED`（advisory）、`MISSING_INPUT`、`TYPE_MISMATCH`、`INVALID_EXECUTION_POLICY`、`UNKNOWN_PERMISSION`（advisory） |
| 模块 | `MODULE_REF_MISSING`、`MODULE_NESTED`、`UNREFERENCED_MODULE`（advisory） |
| 执行交接 | `EXECUTION_NOT_READY`（冻结版本 `execution_ready=False`，`POST /executions` 拒绝时返回） |

第二轮补强的判定口径：

- `BRANCH_MERGE_MISMATCH`：`condition` / `human` 的各分支必须汇合到**同一个** `merge` 节点；
- `TYPE_MISMATCH`：上下游端口**都**声明 `field_types` 时才比较类型，一方未声明则不比较；未知类型名报 `INVALID_NODE_CONFIG`；
- `INVALID_EXECUTION_POLICY`：节点级与工作流级 `execution_policy`（超时、重试、预算、步数）取值越界；
- `UNKNOWN_PERMISSION`：权限名不在 `EXECUTION_PERMISSIONS`（`fs_read`/`fs_write`/`net_fetch`/`model_invoke`/`tool_invoke`）内，只作 warning；同一节点内权限重复是 error；
- `MISSING_INPUT`：节点**已有绑定**时，声明的输入字段必须被绑定覆盖；节点尚未绑定时不触发，避免误判未接线的旧草稿；
- 条件表达式：`inputs.<id>` / `spec.<字段>` / `<节点>.<输出字段>` 的引用必须能解析到已声明输入、已绑定规格字段或该节点的输出字段，否则 `INVALID_BINDING`；两侧都是单字面量或限定了类型的引用时，比较类型必须相容，否则 `TYPE_MISMATCH`。裸标识符交给第三部分运行期变量池，静态阶段不判存在性。

缺陷结构：`{ code, severity, path, message, task_ids, edges, suggestion }`，`path` 为 JSON Pointer。

三态判定：

| 状态 | 条件 |
|---|---|
| `structure_valid` | 无结构类错误 |
| `config_complete` | 结构合法且无配置类错误 |
| `execution_ready` | 前两者成立、能力齐全，且 `executor_available=True` |

P5 起 `executor_available` 由执行器注册表（`FLOWSTUDIO_EXECUTOR_AVAILABLE` / `FLOWSTUDIO_EXECUTOR_NODE_TYPES`）驱动，并要求注册类型覆盖定义中全部 `declared` 节点；默认空注册表下带 `declared` 节点的工作流仍不会被标记为可执行。冻结版本只有 `execution_ready=True` 才能交接执行。

## 9. 最小合法示例

```json
{
  "workflow_id": "0b1f6a3e-7c1d-4a5b-9e2f-1a2b3c4d5e6f",
  "schema_version": "1.0",
  "workflow_type": "software_development",
  "nodes": [
    {"node_id": "start", "type": "start", "name": "开始",
     "config": {"inputs": []}, "outputs": [{"port": "out", "fields": []}]},
    {"node_id": "end", "type": "end", "name": "结束",
     "config": {"outputs": []}, "inputs": [{"port": "in", "fields": []}]}
  ],
  "edges": [
    {"source_node_id": "start", "target_node_id": "end",
     "source_port": "out", "target_port": "in"}
  ],
  "data_bindings": [],
  "resource_bindings": [],
  "modules": [],
  "inputs": [],
  "outputs": [],
  "execution_policy": {},
  "revision": 0
}
```

该定义只含内置节点，`structure_valid`、`config_complete`、`execution_ready` 均为 `True`。
一旦加入 `declared` 节点（`task / llm / agent / multi_agent / tool / knowledge_retrieval / code / http`），`execution_ready` 只有在真实执行器接入后才会变成 `True`。

## 10. 计划草案（P2）

planner 的中间产物，不落库、不带版本号；展开成 `WorkflowDefinition` 后走同一套校验。

```text
WorkflowPlanDraft {
  title, rationale = "",
  inputs: WorkflowInput[] = [],          // 省略时，若存在规格版本则自动声明 input-spec
  nodes: PlanNode[1..100],
  edges: PlanEdge[] = [],
  data_bindings: DataBinding[] = [],
  declared_outputs: { node_id: [field] } = {},
  module_plan: PlanModule[] = []         // 空 = 平铺；非空 = 模块化
}

PlanModule { module_id, name, stage, summary = "", task_ids: Identifier[1..100] }

PlanNode {
  node_id, node_type, name,
  purpose = "",
  task_refs: Identifier[] = [],
  requirement_refs: Identifier[] = [],
  config: object | null                  // task 节点忽略；其余节点缺省时用注册表默认值
}

PlanEdge { source_node_id, target_node_id, source_port?, target_port? }
```

展开规则：

| 情况 | 处理 |
|---|---|
| `task` 节点 | 必须且只能引用一个任务；配置、交付物字段、需求引用都从计划版本派生 |
| `start` / `end` / `merge` | 未给配置时用默认值（`inputs`、空输出、`strategy=all`） |
| 其他节点配置 | 以 `NodeSpec.default_config` 为底座，草案显式 `config` 覆盖；缺 `config_schema.required` 字段时 422 `INVALID_NODE_CONFIG`，逐字段定位到 `/draft/nodes/{index}/config/{field}` |
| 连线省略端口 | 节点只有唯一端口时自动填充；多端口（condition/human）必须显式指定，否则 422 `EDGE_PORT_UNKNOWN` |
| 连线端点不存在 | 422 `EDGE_ENDPOINT_MISSING` |
| 声明输出指向不存在的节点 | 422 `INVALID_NODE_CONFIG` |
| `module_plan` 为空时的 `subflow` 节点 | 422 `INVALID_NODE_CONFIG`（模块必须走 `module_plan`） |
| `module_plan` 非空 | 任务只能出现在模块里；草案主画布只能放非 task/subflow 节点；全部任务必须恰好归入一个模块，否则 422 |
| 模块展开 | 自动生成模块内 start/end、内部依赖边、跨模块依赖边与绑定；模块输出字段是该模块交付物的并集 |
| 任务输入 | 自动转成数据绑定；草案已覆盖同一目标字段时不重复添加 |
| 结构与规则问题（环、不可达、缺 start/end、无效绑定） | 不抛 422，进入 `validation_report`，由调用方决定是否应用 |

草案不携带 `resource_bindings`：能力登记与凭证解析在服务端，草案只描述结构。

生成方式（`POST /projects/{id}/workflow-plans`）：

| `mode` | 行为 |
|---|---|
| `deterministic` | 复用编译器分组，不调模型；用于基线、回归与无密钥演示 |
| `test` | 读取 `fixtures/workflow-plans/{fixture_id}.json`，必须是合法 `WorkflowPlanDraft` |
| `real` | 调已配置模型；契约解析失败最多修复 1 次；无密钥返回 `MODEL_AUTH` |

人工确认三态：应用（approve）、放弃（reject）、按反馈重生成（modify）。`modify` 在请求里带
`previous_draft` 与 `feedback`，提示词据此只改反馈点并输出完整新草案；只有 `real` 能兑现反馈，
`deterministic`/`test` 带这两个字段返回 422 `PLAN_MODE_UNSUPPORTED`，前端保留上一版供对比与恢复。

应用（`POST /projects/{id}/workflow-plan-drafts/apply`）要求 `validation_report.valid=true` 才落库；
同一份草案重复应用幂等返回既有草稿；同一计划版本、同一类型已有另一份草稿时用新草案覆盖它，
沿用草稿 ID 与冻结版本历史。客户端不能指定 `workflow_id`。
