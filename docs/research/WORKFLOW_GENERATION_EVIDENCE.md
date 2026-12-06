# 工作流生成与局部修改：Dify / n8n 源码研究

> 取证日期 2026-12-05。逐个读取 GitHub `main`（Dify）/ `master`（n8n）分支上的文件原文，未锁定 commit，未运行这两个项目。
> 本文只记录"实际读到的机制"，并给出本项目（WorkFlow 第二部分）的落地判断；不搬运其代码、提示词原文或视觉素材。
> 结论与取舍：见第 4 节；未读到的部分：见第 6 节。

## 0. 为什么补这份文档

升级方案 §4 要求"重点研究 Dify 的工作流生成器、n8n 的 AI 工作流生成与局部修改、变量引用机制"。
P1 只做了节点契约、校验与持久化，这三项当时既没有研究证据，也没有实现；本文件补齐研究部分，第 4 节给出 P2/P4 的实现设计。

## 1. Dify：工作流生成器

### 1.1 管线形状：planner → 每类节点的 builder → 装配

`api/core/workflow/generator/__init__.py` 原文只有一句声明：

> Pure prompts, graph types, and tool catalogue helpers for workflow generation. Application orchestration is owned by `services.workflow_generation.runner`.

`api/core/workflow/generator/prompts/planner_prompts.py` 开头写明：

> The planner is the lightweight first step in the slim planner→node-builders pipeline. It receives the user's natural-language instruction and emits a high-level node and edge plan in JSON. Node builders later produce configs that the runner assembles into the final graph. We keep the planner deliberately short — the heavy lifting (config schemas, default values) belongs in the builders.

对应文件与分工：

| 文件 | 职责（读到的证据） |
|---|---|
| `generator/prompts/planner_prompts.py`（15.7 KB） | 只产出**节点与连线的骨架**，不含节点配置 |
| `generator/prompts/builder_prompts.py`（25.3 KB） | 共享配置生成规则（代码节点失败策略、工具参数语义、工具输出语义、变量聚合输出） |
| `generator/prompts/node_builder_prompts.py`（11.1 KB） | 每类节点各自的配置生成提示 |
| `generator/prompts/tool_router_prompts.py`（1.4 KB） | 按语义在已安装工具里选型 |
| `generator/tool_catalogue.py`（28.6 KB） | 把已安装工具整理成"可被规划器精确引用"的目录 |
| `services/workflow_generation/runner.py`（178 KB） | 实际编排：逐节点 builder、装配、容错 |
| `services/workflow_generation/graph_normalizers.py`（40 KB） | 生成图的规范化/清洗 |
| `services/workflow_generation/output_contracts.py`（3.6 KB） | 声明式输出契约的归一化与渲染 |

**对我们最重要的一点**：规划阶段**不生成完整配置**。"先拓扑、后配置"被拆成两次模型调用，且配置阶段是**按节点隔离**生成的（见 `output_contracts.py` 注释："These declarations coordinate isolated builders"）。

### 1.2 planner 的输出契约

`PLANNER_SYSTEM_PROMPT` 的 Output schema 字段：

```text
{ title, description, mode(workflow|advanced-chat), app_name, icon,
  start_inputs[{variable,label,type}],
  nodes[{id,label,node_type,purpose,parent?}],
  edges[{source,target,source_handle?}],
  node_outputs{node_id:[name,...]},
  node_output_contracts{node_id:{name:{meaning,representation}}} }
```

节点的 `purpose` 是一句话；`parent` 只用于 iteration / loop 容器的内部步骤；`source_handle` 只对分支节点（if-else / question-classifier / human-input）给出。

### 1.3 planner 的关键约束（15 条里挑出与本项目直接相关的）

1. 强制 `start` 开头、`end`/`answer` 结尾，简单场景 3–6 个节点，"Do NOT add nodes just in case"。
2. 控制流用**控制流节点**表达，不许塞进提示词：分支 → if-else / question-classifier；逐项 → iteration；直到条件 → loop；多知识源 → 多个 knowledge-retrieval 并行 + 一个 template-transform 合并 + 一个 llm 消费。
3. **已安装工具优先**：能用 tool 节点的步骤，不许降级成 llm / http-request / code；code 只做真正的数据变换。
4. 用户在运行时要填的值必须写进 `start_inputs`，否则下游 `{#start.xxx#}` 会在运行期报 `variable not found`。
5. `node_outputs` 最多 6 个名字/节点、最多 10 个生产者；"consumers may reference ONLY the names declared here"。
6. 只输出 JSON，不带 Markdown 或代码围栏。

第 4、5 条正是"变量引用"的生成侧约束，见第 3 节。

### 1.4 refine（局部修改）怎么做的

同一文件的 `format_existing_graph_section()` 给出 refine 模式的提示词骨架：

> You are REFINING an existing workflow, NOT building one from scratch. … keep everything the instruction does not mention — preserve existing nodes, their order, and their labels wherever the change leaves them untouched. Only add, remove, or rename nodes the requested change actually requires. For every retained edge, copy its `source_handle` verbatim from the list below — branch wiring must survive the refine unchanged.

配套规则：refine 模式下每个保留节点必须带 `action`：`keep`（配置不变）、`update`（用户要求改配置）、`add`（新节点）；被删除的节点直接不出现；只改连线不需要改 action。`format_existing_graph_section` 的注释说明只喂 **id / 类型 / 标题 + 边端点**，因为"planner 决定有哪些节点，它需要形状而不是每个节点的配置"。

即：Dify 的局部修改是**重规划节点集合 + 用 action 标记差异**，配置层只对 `update` 节点重新调用 builder，`keep` 节点的配置原样复用。

### 1.5 声明式输出契约的归一化

`services/workflow_generation/output_contracts.py` 的 `normalize_output_contracts()`：

- 只接受出现在本轮计划里、且 `action != "keep"` 的生产者；
- 名字必须在 `node_outputs` 里出现过；
- 每个生产者最多 6 个输出、全局最多 10 个生产者；
- `meaning` ≤ 160 字符、`representation` ≤ 240 字符；
- 结构不合法的条目**降级丢弃**，退化成"只有名字"的契约，而不是整体失败；
- 注释明确：`keep` 节点"cannot acquire a new representation promise from a refinement plan"。

这段是"生成器自己声明输出、消费方只能引用声明过的输出"的完整实现，比只做 JSON Schema 校验更严。

## 2. n8n：AI 工作流生成与局部修改

### 2.1 包与多智能体分工

实现位于 `packages/@n8n/ai-workflow-builder.ee/src/`（**企业版目录 `.ee`，许可受限，只能借鉴设计，不能复制代码**）。

`src/prompts/README.md` 列出的角色：

| Agent | 职责 |
|---|---|
| Supervisor | 把用户请求路由给合适的专家 |
| Discovery | 找出可用节点、给技巧分类（`subgraphs/discovery.subgraph.ts`，28 KB） |
| Builder | 生成工作流结构并配置参数 |
| Responder | 生成面向用户的回复 |

提示词统一用 `PromptBuilder` 组装（`.section()` / `.sectionIf()` / `.examples()`，输出 XML 或 Markdown，支持 `cache_control`），并按 `agents/`、`chains/`、`shared/` 分目录。

### 2.2 Planner 与 Plan Mode（人工确认）

`src/agents/planner.agent.ts`：

- 结构化输出用 zod：`plannerOutputSchema = { summary, trigger, steps[{description, subSteps?, suggestedNodes?}], additionalSpecs? }`；
- `suggestedNodes` 的描述明确写着 "Copy exact node type names from discovery_context_suggested_nodes. Do not modify, prefix, or invent names."——**节点类型必须来自注册表**，与我们 `NodeRegistry` 的取向一致；
- `MAX_PLANNER_RETRIES = 1`：解析失败时把错误回灌给模型重试一次，仍失败就抛错，不做无限修复；
- 生成后调用 LangGraph 的 `interrupt({ type: 'plan', plan })`，等人工决定 `approve` / `reject` / `modify`；`modify` 会把反馈 + 原计划格式化成文本重新进入 discovery。**计划必须先给人看，再进构建**。

### 2.3 局部修改 = 工具调用，而不是重写整图

`src/tools/` 里的写操作（每个都是带 zod schema 的 LangChain tool，直接作用于当前工作流状态）：

| 工具 | 语义 |
|---|---|
| `add-node.tool.ts` | 新增节点 |
| `update-node-parameters.tool.ts` | 只改某节点的参数 |
| `connect-nodes.tool.ts` / `remove-connection.tool.ts` | 增删连线 |
| `remove-node.tool.ts` / `rename-node.tool.ts` | 删节点、改名 |
| `validate-structure.tool.ts` / `validate-configuration.tool.ts` | 改完立即自检 |

只读工具（`get-workflow-overview`、`get-node-context`、`get-node-parameter`、`node-search`、`get-node-examples`、`get-documentation`、`get-expression-data-mapping`）负责给模型补上下文，避免它猜参数。

这套结构与升级方案 §9 要求的 `WorkflowPatch` 一致：**AI 产出的是操作序列，不是新的完整定义**；每个操作独立校验，失败只影响该操作。

### 2.4 确定性的程序化校验

`src/validation/programmatic.ts` 的 `programmaticValidation()` 串了 9 类检查（`validation/checks/`）：

`connections`、`nodes`、`trigger`、`agentPrompt`、`tools`、`fromAi`、`credentials`、`nodeUsage`（webhook response）、`parameters`。

另外有 `validation/auto-fix/` 目录做可修复项。要点：**校验是纯函数、与模型无关、对整图跑**，LLM 只负责生成，不负责判自己是否合格。这与我们 `workflow_validation.py` 的分工完全一致，可以作为 P2 的验收依据。

### 2.5 参数更新的提示词注册表

`src/prompts/chains/parameter-updater/` 用"模式匹配 + 条件"挑选节点指南与 few-shot：精确匹配（`n8n-nodes-base.set`）、后缀通配（`*Tool`）、前缀通配（`n8n-nodes-base.*`）、子串（`.set`），并可附加条件（如 `ctx.hasResourceLocatorParams`）。

对我们的启发：P2 的节点配置生成不该把所有节点规格一次性塞进 prompt，而应按节点类型检索对应的规格片段与示例——我们的 `NodeSpec.config_schema` 已经具备被检索的结构。

## 3. 变量引用机制

### 3.1 Dify：`{#node_id.field#}` + 声明式输出 + 运行期变量池

- 引用语法是 `{#start.url#}` 这类"节点 + 字段"选择器（planner 规则 10 直接以 `{#start.xxx#}` 举例）；
- 下游只能引用 `node_outputs` 里声明过的名字（规则 16："consumers may reference ONLY the names declared here"）；
- 用户运行时要填的值必须进 `start_inputs`，否则运行期 `variable not found`；
- 运行侧有 `api/core/workflow/variable_pool_initializer.py` 初始化变量池，`template_rendering.py` 用**沙箱内**的 Jinja2 渲染（`CodeExecutor.execute_workflow_code_template`，`CodeExecutionError` → `TemplateRenderError`），不在宿主进程里 eval；
- 生成侧把用户的显式约束与"不要从输出名推断单位/时区"写进了契约渲染（`format_output_contracts_section`）。

**结论**：Dify 的变量引用是"编译期声明 + 运行期变量池 + 沙箱渲染"三段式，缺一段都会在运行期炸。

### 3.2 n8n：`{{ $json.field }}` 表达式 + 执行期解析 + 给模型看真实数据

- 节点参数里用表达式（`{{ $json.fieldName }}` 一类），运行期按当前 item 解析；
- `get-expression-data-mapping.tool.ts` 的描述是 "Get the resolved expression values from the last workflow execution"——它把**上次执行解析出的真实值**喂给模型，而不是只给 schema；
- 配合 `get-node-context` / `get-node-parameter` / `node-search`，模型写表达式前能拿到真实字段名与示例值。

**结论**：n8n 让"引用什么"有事实依据（真实执行数据），而不是靠猜字段名。

### 3.3 对照本项目的 `DataBinding`

我们已有的（`tech/flowstudio_contracts/workflow_nodes.py`、`backend/app/domain/workflow_validation.py`）：

- `DataSourceRef` 支持 `node_output` / `workflow_input` / 常量，`target` 是 `(node_id, field)`；
- 校验：目标节点存在、上游节点存在、上游**已声明的输出字段**包含被引用字段（`producer.outputs[].fields`）、全局输入已声明——这已经是 Dify 规则 16 的等价物；
- 资源绑定与数据绑定分离，不参与拓扑。

本次补齐的缺口（P1 收尾，见第 4.3 节）：

- **上游可达性**：原先只查"字段存在"，没查"该上游是否在目标节点的执行路径上游"。Dify 靠运行期变量池天然过滤，我们在纯静态校验里必须自己算，否则一个"下游引用上游、上游引用下游"的绑定在静态检查下是合法的。

仍缺（属于 P3/P5，不在本次范围）：

- 目标字段是否存在于目标节点声明的输入端口（现在输入端口普遍不声明 `fields`，强查会误报，等 P3 的节点配置器和 P5 的执行契约再收紧）；
- 运行期变量池与"未解析引用"报错（需要执行器，属于第三部分）。

## 4. 落地到本项目

### 4.1 P2（Workflow Planner Agent）建议采用的三段式

```text
Design Spec ──► planner（只出骨架）
                 { title, nodes[{id,type,purpose}], edges, declared_outputs, module_budget }
                       │
                       ▼
              node builders（按 NodeRegistry 逐个节点生成配置）
                       │
                       ▼
        确定性校验（workflow_validation）+ 有界修复（最多 1 次）
                       │
                       ▼
              WorkflowDefinition（草稿）→ 人工确认 → 冻结
```

与 Dify/n8n 的对应关系：

- 骨架/配置分离 ← Dify planner→builders；
- 节点类型只能来自 `NodeRegistry` ← Dify 规则（node_type 枚举）+ n8n `suggestedNodes` 必须照抄；
- 生成前先给人看计划 ← n8n Plan Mode（`interrupt`）；
- 一次修复上限 ← n8n `MAX_PLANNER_RETRIES = 1`；
- 校验纯函数 ← n8n `programmaticValidation` + 我们现有校验器。

必须守住的差异：我们的节点是"软件工程任务/模块"，不是通用自动化节点；planner 的输出必须带 `stage` 与需求覆盖，否则 `REQUIRED_UNCOVERED` 一定触发。模块预算（主画布只出 `subflow`）要写进 planner 约束，而不是靠事后裁剪。

### 4.2 P2 需要新增的契约（尚未实现）

- `WorkflowPlanDraft`：`title / nodes[{node_id,node_type,name,purpose,task_refs}] / edges / declared_outputs{node_id:[field]} / module_plan[]`；
- `module_plan[]`：`{module_id,name,stage,task_ids[]}`，与现有 `WorkflowModule` 对齐，避免 planner 直接产出嵌套；
- 生成入口：`POST /api/v1/projects/{id}/workflow-plans`（产出草案，不落库）+ 应用草案到草稿；
- `declared_outputs` 必须与 `NodeSpec.output_ports` 相容，否则在校验阶段报 `INVALID_BINDING`。

### 4.3 P4（`WorkflowPatch`）建议采用的操作集

对齐 n8n 的写工具，我们的 patch 只需要以下操作（每个独立可校验）：

| 操作 | 说明 |
|---|---|
| `add_node` | 在指定作用域（main 或 module）插入节点，类型必须在 `NodeRegistry` |
| `update_node` | 只改名称/配置字段，禁止改 `node_id` 与 `type` |
| `remove_node` | 连带删除相关边与绑定（或拒绝并要求显式清边） |
| `connect` / `disconnect` | 增删控制边，端口必须存在 |
| `bind` / `unbind` | 增删数据/资源绑定 |
| `rename_node` | 名称修改（已有实现可复用） |

约束：

- patch 必须携带 `expected_revision`（复用现有 CAS）；
- 人工锁定字段在 patch 中不可覆盖（需要新增 `locked_fields`，参考 n8n 对 `keep` 节点的处理）；
- 应用前展示差异、应用后跑全量校验，任一操作失败整体回滚（事务内或内存副本上重放）。

### 4.4 本次已落地的代码改动

`backend/app/domain/workflow_validation.py` 的 `_binding_issues()` 增加"上游可达性"检查：
数据绑定的 `source.node_id` 必须通过控制边可达 `target.node_id`，否则报 `INVALID_BINDING`（"不在…的上游，绑定在执行路径上不可获得"）。
主画布与每个模块分别计算，避免跨作用域误判。测试见 `backend/tests/test_workflow_validation.py`。

## 5. 与现有实现的差距

| 能力 | Dify / n8n 的做法 | 我们的现状 |
|---|---|---|
| 骨架与配置分离 | planner 只出 nodes/edges，builders 出配置 | **无生成器**（P2）；编译器是确定性转换，不调模型 |
| 节点类型受注册表约束 | 枚举 + 必须照抄 | 已满足：`NodeRegistry` + `validate_workflow` |
| 未声明输出不可引用 | `node_outputs` 白名单 + 运行期变量池 | 已满足：`producer.outputs[].fields` 校验 |
| 绑定必须在上游 | 运行期变量池保证 | 本次补齐（静态可达性） |
| 局部修改 | 操作序列（工具调用 / refine+action） | 无（P4） |
| 人工确认再构建 | `interrupt(approve/reject/modify)` | 有"冻结"但没有"计划确认"环节（P2） |
| 确定性校验 | 9 类 checks + auto-fix | 已满足且更细（结构化错误码 + 三态） |
| 生成修复次数上限 | 1 次 | P2 需照此设定，禁止无限重试 |

## 6. 未细读 / 未验证

- Dify `builder_prompts.py`、`node_builder_prompts.py`、`tool_router_prompts.py`、`runner.py`、`graph_normalizers.py` **只读了目录与首部注释，没有逐行读**；其中"逐节点 builder 的调用顺序、失败重试、规范化规则"未取证。
- Dify 的变量池实现已迁至 `graphon` 包（`template_rendering.py` 只是薄封装），本次没有进入该包核对变量解析细节；`variable not found` 的措辞来自 planner 提示词，不是运行期源码。
- n8n 的 `builder.prompt.ts`、`update-node-parameters.tool.ts` 正文、`validation/auto-fix/` 具体规则未读；`interrupt` 的恢复语义只依据 `planner.agent.ts` 的调用点。
- 两个项目的 commit 未锁定；结论按 2026-12-05 的 `main` / `master` 成立。
- 许可：n8n 该包在 `.ee` 目录下，Dify 为 Apache 2.0 修改版；本文只借鉴机制，若后续要移植代码/提示词必须逐项复核许可与署名。

## 7. 来源

Dify（`main`）：

- `api/core/workflow/generator/__init__.py`
- `api/core/workflow/generator/prompts/planner_prompts.py`
- `api/core/workflow/generator/prompts/{builder_prompts,node_builder_prompts,tool_router_prompts}.py`（目录级）
- `api/core/workflow/generator/tool_catalogue.py`（目录级）
- `api/services/workflow_generation/{runner,graph_normalizers,output_contracts}.py`
- `api/core/workflow/template_rendering.py`
- `api/core/workflow/variable_pool_initializer.py`（目录级）

n8n（`master`）：

- `packages/@n8n/ai-workflow-builder.ee/src/agents/planner.agent.ts`
- `packages/@n8n/ai-workflow-builder.ee/src/prompts/README.md`
- `packages/@n8n/ai-workflow-builder.ee/src/validation/programmatic.ts`
- `packages/@n8n/ai-workflow-builder.ee/src/validation/checks/`（目录）
- `packages/@n8n/ai-workflow-builder.ee/src/tools/`（目录，含 `add-node`、`update-node-parameters`、`connect-nodes`、`remove-node`、`remove-connection`、`rename-node`、`validate-structure`、`validate-configuration`）
- `packages/@n8n/ai-workflow-builder.ee/src/tools/get-expression-data-mapping.tool.ts`
