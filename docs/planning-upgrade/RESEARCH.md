# 研究与借鉴结论（P0 交付）

> 研究分两批：2026-11-15 的参考项目调研（机制层面）与 2026-12-05 的生成/局部修改补研（逐文件源码取证）。
> 全部结论只用于设计判断，不搬运代码、提示词原文或视觉素材。
> 逐文件证据见 [`docs/research/WORKFLOW_GENERATION_EVIDENCE.md`](../research/WORKFLOW_GENERATION_EVIDENCE.md)；第一轮调研原文见 [`REFERENCE_PROJECTS.md`](../research/REFERENCE_PROJECTS.md)。

## 1. 研究方法与边界

- 打开官方仓库/文档的**具体文件**再下结论，不靠 README 概述或二手博客。
- 记录"读到的机制"与"我们的判断"两件事，分开写，避免把借鉴写成事实。
- 未运行 Dify / n8n / Flowise 等参考项目；未锁定 commit，结论按取证日期的 `main` / `master` 成立。
- 未读到实现细节的地方明确留白（见 `WORKFLOW_GENERATION_EVIDENCE.md` 第 6 节），不补齐想象。
- 许可边界：Dify 为 Apache-2.0 修改版、n8n AI Workflow Builder 在 `.ee` 企业版目录，均不能按"无条件宽松"处理；只借鉴机制。

## 2. 第一轮：画布、执行与人工介入（2026-11-15）

| 项目 / 取证位置 | 已确认机制 | 对本项目的决定 |
|---|---|---|
| Dify `web/app/components/workflow/index.tsx` | `nodeTypes` / `edgeTypes` 注册、只读模式、变量类型匹配入口、draft 同步 | 保留"主画布 + 按需详情"；业务数据与布局分开；不引入协作/数据集/工具市场 |
| n8n 执行顺序与执行记录文档 | 运行记录独立于工作流定义；画布位置不影响执行语义 | 明确"布局无业务效力"；执行历史将来独立存储，不塞进 `WorkflowDefinition` |
| Flowise `packages/components/src/Interface.ts` | 节点元数据 / 参数 / 实例三层分离，输入输出与动态选项接口 | 对应到 `NodeSpec`（元数据）、`config_schema`（参数）、节点实例 `config`（实例）三层，不引入任意 code 节点 |
| LangGraph Interrupts | checkpoint + thread_id 恢复，恢复可能重入节点 | 人工确认（P2）与执行恢复（P5）采用"持久等待 + 幂等对账"，不替代现有纯 DAG 编排 |
| React Flow 自定义节点 / 保存恢复 | 自定义节点组件、handle、`nodes/edges/viewport` 可序列化 | 继续用 `@xyflow/react`；画布布局不并入工作流契约 |
| MetaGPT `product_manager.py` | 角色 + 固定 SOP + 中间产物 | 只借鉴"角色/活动/产物"分层；本项目 PM 的输出是任务，不是 PRD |
| OpenHands 架构与仓库边界 | Agent Canvas / Server / SDK / 事件分层 | 参考执行边界与产物管理；不嵌入整套执行部署 |
| DeepSeek JSON Output | JSON 模式、token 上限、截断与空白处理 | Provider 适配 + 严格 Schema + 有界修复；合法 JSON ≠ 合法计划 |

## 3. 第二轮：生成、局部修改与变量引用（2026-12-05）

### 3.1 Dify：planner → builders 两段式

取证文件：`api/core/workflow/generator/prompts/planner_prompts.py`、`api/core/workflow/generator/__init__.py`、`api/services/workflow_generation/{runner,graph_normalizers,output_contracts}.py`、`api/core/workflow/template_rendering.py`。

| 机制 | 证据要点 | 借鉴方式 |
|---|---|---|
| 骨架与配置分离 | planner 只输出 `nodes[{id,label,node_type,purpose}]` 与 `edges`，配置交给按节点类型隔离的 builders | P2 的 `WorkflowPlanDraft` 只描述拓扑与类型，配置生成单独一步 |
| 节点类型受约束 | planner 的 `node_type` 是枚举，工具必须来自目录 | 节点类型只能来自 `NodeRegistry`，未知类型在校验前就被拒 |
| 声明式输出 | `node_outputs` 白名单（每节点 ≤6、≤10 个生产者），消费方只能引用声明过的名字 | 已有等价物：`producer.outputs[].fields` + `INVALID_BINDING` |
| refine 用 action 标记差异 | `keep / update / add`，被删节点不出现；`keep` 节点配置原样复用 | P4 的 patch 只改被点名的部分，未提及的节点与连线保持不变 |
| 生成侧约束写进提示词 | 控制流用控制流节点、已装工具优先、运行期输入必须进 `start_inputs` | P2 planner 提示词照此写"模块预算"和"需求覆盖"约束，不靠事后裁剪 |
| 输出契约归一化 | 结构不合法降级为"只有名字"，不整体失败 | P2 对 `declared_outputs` 做同样的降级策略，同时保留校验告警 |

### 3.2 n8n：计划确认与工具化局部修改

取证文件：`packages/@n8n/ai-workflow-builder.ee/src/agents/planner.agent.ts`、`src/prompts/README.md`、`src/validation/programmatic.ts`、`src/validation/checks/`、`src/tools/`、`src/tools/get-expression-data-mapping.tool.ts`。

| 机制 | 证据要点 | 借鉴方式 |
|---|---|---|
| 结构化计划 + 有限重试 | zod schema；`MAX_PLANNER_RETRIES = 1`，失败回灌一次后抛错 | P2 单次修复上限 1，禁止无限自我修复 |
| 计划先给人看 | LangGraph `interrupt({type:'plan'})`，人工 `approve / reject / modify` | P2 生成草案后先展示，人工确认后才落草稿 |
| 局部修改是操作序列 | `add-node`、`update-node-parameters`、`connect-nodes`、`remove-node`、`remove-connection`、`rename-node` 等独立工具，每个带 schema | P4 `WorkflowPatch` 采用同构操作集，每个操作独立校验、失败只影响该操作 |
| 改完立即自检 | `validate-structure` / `validate-configuration` 工具 | patch 应用后跑全量 `workflow_validation`，再返回 |
| 确定性校验与模型解耦 | 9 类 checks（connections / nodes / trigger / agentPrompt / tools / fromAi / credentials / nodeUsage / parameters） | 已有更细的 36 个结构化缺陷码；P2 不新增第二套规则 |
| 写表达式前先看真实数据 | `get-expression-data-mapping` 读取上次执行解析值 | P5 执行器落地后，把"实际产出字段"回喂给 patch/生成，而不是让模型猜 |

### 3.3 变量引用的三段式

- Dify：编译期声明（`node_outputs`）→ 运行期变量池 → 沙箱内 Jinja2 渲染。缺任一段都会在运行期报 `variable not found`。
- n8n：`{{ $json.field }}` 运行期解析，配合"上次执行的真实值"让模型有事实依据。
- 本项目：`DataBinding` 已有"声明字段存在"的静态校验；本次补上"来源必须在上游可达"（`INVALID_BINDING`）。运行期变量池属于 P5，不在静态校验里假装能算。

## 4. 采纳与不采纳

| 采纳 | 理由 |
|---|---|
| 骨架/配置两段式 | 单次 prompt 同时出拓扑和配置，出错时无法定位是"结构错"还是"配置错" |
| 计划先确认 | 生成成本高、错误代价大；人工确认与现有"冻结"互补 |
| patch 操作集 | 完整重写会覆盖用户手工修改，违反"人工修改保护"约束 |
| 确定性校验独立于模型 | 模型不判自己是否合格；这条已有实现，继续作为验收依据 |
| 按节点类型检索规格 | 注册表已有 `config_schema`，没必要把 10 类节点全塞进一个 prompt |

| 不采纳 | 理由 |
|---|---|
| Dify/n8n 的节点语义与执行引擎 | 本项目节点是"软件工程任务/模块"，不是通用自动化节点 |
| 直接搬 `interrupt` / LangGraph 依赖 | 引入图运行时与 checkpoint 依赖，与"本地轻量、不引入不必要服务"冲突；P2 用持久化草案 + 显式确认接口实现等价语义 |
| Dify 的变量池实现 | 属于执行期（P5），当前没有执行器，先只做静态可达性 |
| n8n `.ee` 代码或提示词 | 许可受限，只借鉴机制 |

## 5. 研究结论如何映射到代码

| 结论 | 当前落点 | 状态 |
|---|---|---|
| 节点类型只能来自注册表 | `tech/flowstudio_contracts/node_registry.py` + `workflow_validation.py` | 已实现 |
| 未声明输出不可引用 | `_binding_issues()` 校验 `producer.outputs[].fields` | 已实现 |
| 绑定来源必须在上游 | `_binding_issues()` 的 BFS 可达性检查 | 已实现（P1 收尾） |
| 骨架/配置分离 | 无 | P2 |
| 计划先确认 | 无（只有冻结） | P2 |
| patch 操作集 | 无 | P4 |
| 真实执行数据回喂 | 无 | P5 |

## 6. 仍未验证

- Dify 的 `runner.py`（178 KB）与 `graph_normalizers.py`（40 KB）只读了首部注释，逐节点 builder 的调用顺序、失败重试与规范化规则未取证。
- Dify 变量池已迁至 `graphon` 包，本次未进入；`variable not found` 的措辞来自 planner 提示词，不是运行期源码。
- n8n `builder.prompt.ts`、`update-node-parameters.tool.ts` 正文、`validation/auto-fix/` 规则未读；`interrupt` 的恢复语义只依据调用点。
- 所有参考项目未运行、未锁 commit，机制结论不包含性能与稳定性判断。
