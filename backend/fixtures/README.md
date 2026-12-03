# TEST fixture 目录

TEST 模式的规划请求必须显式指定 `fixture_id`，服务端只会读取本目录下同名 JSON 文件；
未知 fixture 直接 422，不会静默伪造结果。

文件名即 fixture ID，例如 `diamond.json` → `fixture_id="diamond"`。

文件内容必须是一个合法的 **TaskProposal**：

```json
{
  "schema_version": "1.0",
  "tasks": [
    {
      "task_id": "A",
      "name": "示例任务",
      "description": "任务说明",
      "category": "design",
      "stage": "design",
      "priority": "medium",
      "assigned_role": "architect",
      "dependencies": [],
      "inputs": [],
      "deliverables": [{"id": "doc", "text": "交付说明"}],
      "acceptance_criteria": ["结果可观察"],
      "source_requirement_ids": ["R1"],
      "rationale": "",
      "assumptions": [],
      "estimated_effort": null
    }
  ],
  "blocking_questions": []
}
```

约定：

- `blocking_questions` 非空或存在 `impact=critical` 的假设 → PlanningRun 进入 `NEEDS_INPUT`。
- 结构或图校验失败 → `FAILED`，错误码 `MODEL_SCHEMA`。
- 本目录**不放产品案例或预设模板**；fixture 只用于结构验证与前端联调。
- fixture 注册属于 C 的 T04 范围，当前实现只按文件名读取，后续由真实 Provider 替换。

## 模块草案 fixture（scope=OUTLINE）

`modules-basic.json` 用于 `scope=OUTLINE`：顶层是 **ModuleOutlinePayload**，
包含 `modules`、`tasks` 与 `blocking_questions`。约束：

- 每个模块恰好 1 个粗任务，粗任务的 `module_id` 指向该模块；
- 模块 `outputs` 与粗任务 `deliverables` 的 id、说明完全一致，且 `outputs.id` 全计划唯一；
- 模块 `depends_on` 与粗任务 `dependencies` 引用本草案内的 id、无环；
- 粗任务必须覆盖规格中的 `must` 需求，并通过确定性 `build_plan` 校验。

同一 fixture 不会在 `scope=FULL` 下解析；作用域不匹配时运行以 `MODEL_SCHEMA` 失败，
而不是静默降级。
