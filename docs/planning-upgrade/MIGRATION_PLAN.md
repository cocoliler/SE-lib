# 新旧系统兼容与迁移方案（P0 交付）

> 结论：本次升级是**加法式**演进——旧的任务模型、计划版本、编排器和画布全部保留，工作流是叠加在它们之上的一层。
> 不做破坏性字段改名，不批量重写历史数据；旧计划按需编译成工作流草稿。

## 1. 原则

1. **旧数据只读不动**：`plans`、`plan_revisions`、`tasks`、`task_dependencies`、`layouts` 保持原结构与原语义。
2. **按需生成**：不把每个 `PlanRevision` 预先转成工作流；用户点"生成草稿"时才编译。
3. **契约只增不改**：新增 DTO 与操作，既有 19 个操作的行为与字段不变。
4. **失败可回退**：迁移只新增两张表，回退即删表；旧功能不依赖新表。
5. **同输入同结果**：编译器确定性，`workflow_id` 由内容散列，重复生成能被识别而不是产生多份副本。

## 2. 旧模型 → 工作流映射

| 旧字段/结构 | 新位置 | 规则 |
|---|---|---|
| `Task.task_id` | `node_id` | 原样保留，保证追溯 |
| `Task.title` | `node.name` | 原样 |
| `Task.description` | `task.config.description` | 原样 |
| `Task.assigned_role` | `task.config.assigned_role` | 原样，仅表示建议角色 |
| `Task.priority` | `task.config.priority` | 原样 |
| `Task.deliverables[]` | `task.config.deliverables[]` + `node.outputs[].fields` | 交付物 ID 成为可绑定字段 |
| `Task.acceptance_criteria` | `task.config.acceptance_criteria` | 原样，不可为空 |
| `Task.dependencies[]` | `ControlEdge` | 方向 `依赖 → 任务` |
| `Task.source_requirement_ids` | `node.requirement_refs` | 参与需求覆盖统计 |
| `Task.inputs[]`（spec/task） | `DataBinding` | `spec → spec_field`，`task → node_output` |
| `Task.stage` | 折叠分组依据 | 仅在任务数超过阈值时使用 |
| `PlanRevision.tasks` | `WorkflowDefinition.nodes` / `modules[].nodes` | 编译输入 |
| `PlanRevision.id` | `workflows.plan_revision_id` | 记录来源；同一计划重复编译由 `workflow_id` 拦截，不靠数据库唯一约束 |
| `Layout`（按 `plan_revision_id`） | 不迁移 | 画布位置仍按计划版本独立保存；工作流画布本地重算 |

不做的事：不把普通 `task` 猜成 `llm` / `agent`；不为历史任务自动创建 `resource_bindings`；不改写原 `PlanRevision`。

## 3. 数据库迁移

| 项 | 内容 |
|---|---|
| 迁移文件 | `backend/migrations/versions/4a7d9c2e5b81_workflow_tables.py` |
| 上游 | `7c1d2a9f4b30`（`plan_revision_name`） |
| 新增表 | `workflows`、`workflow_versions` |
| 数据回填 | **无**。新表初始为空，草稿在用户操作时创建 |
| 索引 | `ix_workflows_project_created`、`ix_workflow_versions_workflow_created` |
| 唯一约束 | `workflow_versions(workflow_id, revision)` |
| 外键 | `project_id → projects`（CASCADE）、`spec_revision_id → spec_revisions`（SET NULL）、`plan_revision_id → plan_revisions`（SET NULL）、`workflow_id → workflows`（CASCADE） |
| 启动行为 | 应用启动自动升级到 head；`test_alembic_startup.py` 断言两张表存在 |

`plan_revision_id` 不做唯一约束：导入或草案应用产生的工作流可以指向同一计划版本，重复编译由确定性 `workflow_id` 与 `workflow_exists` 拦截。

回退：

```powershell
cd backend
./.venv/Scripts/python.exe -m alembic downgrade 7c1d2a9f4b30
```

`downgrade` 会删除两张新表。**执行前必须先导出需要保留的工作流**（`GET /api/v1/workflows/{id}/export`），否则草稿与冻结版本一起丢失；旧功能不受影响。

## 4. API 兼容

| 类别 | 变化 |
|---|---|
| 既有操作 | 19 个路径、请求体、响应体不变 |
| 新增操作 | 10 个工作流操作（创建、读取、保存、校验、冻结、版本列表、版本详情、导出、导入、恢复） |
| 错误体 | 仍为 `{error:{code,message,issues?}}`；`ErrorCode` 未新增枚举值 |
| 缺陷码 | `IssueCode` 新增 15 个，旧 21 个含义不变 |
| 幂等 | 新增写操作全部支持幂等键；重复提交返回首次结果 |
| 状态码 | 创建/冻结/导入 201、读取/保存/恢复/校验/导出 200、保存冲突 409、校验失败或身份改写 422、越权或不存在 404 |

注意：校验接口是 `POST /api/v1/workflow-definitions/validate`（不落库、不读库）。历史文档里出现过的 `/workflows/validations` 是早期草稿路径，已废弃。

## 5. 前端兼容

- 旧"任务规划 / 画布"页签完全不动，仍按 `PlanRevision` + `Layout` 工作；
- 新增"工作流"页签独立请求新接口，不读旧布局表；
- 旧 `flowstudio.workspace.v1` 本地存储继续可读；工作流页签只额外使用一个 `workflowId` 记录；
- 导入 JSON 走文件选择，不覆盖当前草稿：导入总是创建新身份的新草稿。

## 6. 迁移步骤（已执行）

1. 扩展契约与节点注册表，重新生成 28 个产物；
2. 新增领域校验器与编译器；
3. 加迁移 `4a7d9c2e5b81`，建两张表；
4. 加仓储、服务、10 个路由；
5. 加前端页签与 HTTP 客户端；
6. 跑后端全量测试、前端 24 项、契约一致性检查；
7. 浏览器冒烟：生成 → 下钻 → 冻结 → 只读快照 → 恢复 → 导入。

## 7. 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 旧计划任务数超过 100 | 编译被 `NODE_COUNT` 拒绝 | 保持 `MAX_TASKS=100` 与旧上限一致；超限先拆分计划 |
| 历史任务缺少 `acceptance_criteria` | `TaskConfig` 校验失败 | 编译器原样传递，由保存前校验报错；不回填伪造内容 |
| 折叠改变主画布视图 | 用户以为任务丢了 | `subflow` 带 `task_refs` 与 `task_count`；需求覆盖跨模块统计 |
| 工作流与计划版本双写不一致 | 用户改了计划、工作流没更新 | 草稿只记录来源，不自动同步；重新生成会产生新 `workflow_id`，需用户确认 |
| 冻结版本被误改 | 审计失效 | 版本表只追加；恢复只写草稿行；`revision` CAS |
| 删除项目连带删除工作流 | 数据丢失 | 外键 CASCADE 是预期行为；导出包可用于迁移 |

## 8. 验收清单

- [x] 旧 19 个操作回归通过（后端全量测试含原有用例）
- [x] 新表随启动自动创建，回退脚本可执行
- [x] 旧计划可编译，任务 ID、依赖、验收条件、需求引用不丢失
- [x] 同一计划版本重复生成被 `DUPLICATE_ID` 拒绝
- [x] 导入换新身份，客户端校验声明被忽略
- [x] 恢复只改草稿，冻结版本内容不变
- [x] 旧前端页面与新页签同时可用（2026-12-06 逐页点检设计规格、任务列表/旧画布、版本与布局、本地历史、后端工作区、深色外观与新工作流页签，控制台无 JS 异常）
