# 数据库设计
SQLite + SQLAlchemy + Alembic，foreign_keys=ON，WAL，busy_timeout=5000ms。短事务，模型调用在事务外。时间 UTC；UUID 存 TEXT；JSON 需应用 Schema 验证和 json_valid 检查。

## 当前表与约束
| 表 | 关键列与约束 / 索引 |
|---|---|
| projects | id PK, name, archived_at, created_at |
| specs | id PK, project_id FK UNIQUE, latest_revision |
| spec_revisions | id PK, spec_id FK, revision, content_json, hash, created_at；UNIQUE(spec_id,revision) |
| planning_runs | id PK, spec_revision_id FK, status CHECK, mode CHECK, fixture_id?, config_json, proposal_json?, report_json?, error_json?, usage_json?, attempt_count, created_at；索引(status,created_at) |
| planning_attempts | (planning_run_id,attempt_no) PK, request_hash, response_json/text, usage_json, error_json, timestamps；不保存 Key |
| plans | id PK, project_id FK, latest_revision |
| plan_revisions | id PK, plan_id FK, revision, spec_revision_id FK, planning_run_id FK nullable, parent_revision_id FK nullable, policy_json, source, origin_mode, confirmed_assumption_ids_json, hash, created_at；UNIQUE(plan_id,revision) |
| tasks | (revision_id,task_id) PK, name,description,category,stage,priority,assigned_role, rationale, effort_json?；按 revision_id/stage 索引 |
| task_dependencies | (revision_id,source_task_id,target_task_id) PK；两端复合 FK → tasks；CHECK source≠target |
| task_details | (revision_id,task_id) PK/FK, inputs_json,deliverables_json,acceptance_json,requirement_ids_json,assumptions_json；一对一结构化详情 |
| plan_derivations | revision_id PK/FK, stages_json,batches_json,order_json,report_json,rules_version；派生缓存 |
| layouts | plan_revision_id PK/FK, revision, positions_json, notes_json, viewport_json；notes_json 为 CanvasNote 数组（id/text/x/y/color?），不是 task_id→文本映射 |
| workflows | id PK, project_id FK, spec_revision_id FK nullable, plan_revision_id FK nullable（不设唯一约束；同一计划重复编译由确定性 workflow_id 拦截，导入/草案应用可多条）, workflow_type, name?, definition_json, validation_json, requirement_ids_json, input_hash, revision, created_at, updated_at |
| workflow_versions | id PK, workflow_id FK, revision, name?, definition_json, validation_json, input_hash, created_at；UNIQUE(workflow_id,revision)，只追加 |
| workflow_layouts | workflow_id PK/FK, revision, positions_json, viewport_json；P3 画布坐标，独立 CAS；坐标键按 `作用域:节点 id` 存（如 `mod-build:B01`），不进 definition_json 与冻结版本 |
| execution_handoffs | id PK, version_id FK, workflow_id FK, input_hash, status, run_id?, reason?, request_json, created_at；UNIQUE(version_id,input_hash)，P5 交接历史独立存储，不写回冻结版本 |
| commands | (scope,idempotency_key) PK, request_hash,result_json,created_at；持久重试去重 |

任务和依赖单独关系表，以数据库约束保护引用；规格、规划配置和任务内部短数组使用 JSON，避免每条字符串都建表，也不把整个系统塞进一个 JSON。
完整候选 proposal_json 保留模型输出审计；正式任务从规范化表读取，候选不是第二个可编辑事实源。

## 保存事务
校验在事务外计算候选及 input_hash；事务内重查 spec 存在及配置合法、比较 expected_revision，插入快照、tasks/details、dependencies、derivations、layout 与 command，再 CAS 更新 head。
所有成功或全部回滚；UNIQUE 防并发同版本。409 返回 current_revision；数据库忙超过 5 秒返回 503 STORAGE_BUSY，不报告保存成功。
项目与规格归档不级联删除历史。P0 无硬删除接口。plan 与 spec 必须属于同 project，由服务校验。
任务依赖复合 FK 保证不能跨版本引用。环/需求 JSON 引用由纯验证器负责；库约束不能替代业务检查。

## ER
```mermaid
erDiagram
 PROJECT ||--|| DESIGN_SPEC : owns
 DESIGN_SPEC ||--o{ SPEC_REVISION : versions
 SPEC_REVISION ||--o{ PLANNING_RUN : informs
 PLANNING_RUN ||--o{ PLANNING_ATTEMPT : attempts
 PROJECT ||--o{ WORKFLOW_PLAN : owns
 WORKFLOW_PLAN ||--o{ PLAN_REVISION : versions
 SPEC_REVISION ||--o{ PLAN_REVISION : sources
 PLANNING_RUN o|--o{ PLAN_REVISION : proposes
 PLAN_REVISION ||--|{ TASK : contains
 TASK ||--|| TASK_DETAIL : describes
 PLAN_REVISION ||--o{ TASK_DEPENDENCY : relates
PLAN_REVISION ||--|| PLAN_DERIVATION : derives
PLAN_REVISION ||--o| LAYOUT : displays
PROJECT ||--o{ WORKFLOW_DRAFT : owns
PLAN_REVISION ||--o| WORKFLOW_DRAFT : compiles
WORKFLOW_DRAFT ||--o{ WORKFLOW_VERSION : freezes
WORKFLOW_DRAFT ||--o| WORKFLOW_LAYOUT : displays
WORKFLOW_VERSION ||--o{ EXECUTION_HANDOFF : records
```

## 工作流草稿与冻结版本
- 整份 `WorkflowDefinition` 以 `definition_json` 存一行；模块没有独立行与独立版本号，随所属工作流保存与校验。
- `revision` 是草稿 CAS 版本号：保存与恢复都要求 `expected_revision` 匹配，成功 +1；冻结读取草稿当前 revision 并写入 `workflow_versions`，同版本重复冻结幂等返回既有行。
- `validation_json` 与 `input_hash` 由服务端重算后落库，不接受客户端提交的报告。
- 导入（`POST /projects/{id}/workflows/import`）换新 `id`、清空 `plan_revision_id`、重算校验后插入新行，因此导入不会复用或覆盖原草稿；导入草稿的 `plan_revision_id` 为 NULL。
- 恢复（`POST /workflows/{id}/restore`）只写草稿行，冻结版本保持只读；版本与草稿必须属于同一 workflow。
- 画布布局（`workflow_layouts`）按 `workflow_id` 单独存坐标与视口，独立 `revision` 做 CAS；拖动节点不递增业务 `revision`、不重算 `input_hash`，也不出现在冻结版本 diff 中（ADR 013）。模块与画布都可能叫 `start`/`end`，因此坐标键必须带作用域前缀。
- 执行交接（`execution_handoffs`）只登记冻结版本的交接请求与回执，`UNIQUE(version_id,input_hash)` 保证幂等；`run_id` 是第三方的关联标识，本仓库不执行、不写运行失败回冻结版本。

## 迁移与恢复
每次模型/索引变化单独 Alembic revision；测试空库升级和上一版本升级；发布前 SQLite backup API 备份，不能只复制活跃 WAL 主文件。
生产失败恢复备份，不承诺所有降级脚本可保留新数据。数据库、密钥和日志不提交 Git。
启动检测版本与完整性；旧 CLI 库独立保留，不能原地解释为新 Schema。
P2 新增 runs/task_runs/attempts/artifacts/events/approvals；规划表不迁移成执行表。

## 实现状态（E）
- 迁移脚本位于 [backend/migrations](../../backend/migrations)，首个 revision 建全部表与索引；`FLOWSTUDIO_USE_ALEMBIC=0` 时退化为 create_all，仅供测试/快速试跑。
- 连接参数在 [db.py](../../backend/app/persistence/db.py)：foreign_keys=ON、WAL、busy_timeout=5000ms；写冲突映射 503 STORAGE_BUSY。
- 正式任务从 tasks/task_dependencies/task_details 读取，`proposal_json` 只作模型输出审计；`report_json` 保存该次规划的报告，使 PlanningRun 可复核。
- Layout 的 notes 语义随契约调整见上表；导出时 `spec_snapshot` 取自 spec_revisions.content。
