"""P6 完整案例验收：规格 → 生成 → 人工修改 → 冻结 → 交接 + 回归演练。

默认对本地服务执行（先运行 backend/scripts/dev.ps1 或 uvicorn）：
    python scripts/p6_acceptance.py --base-url http://127.0.0.1:8000

只使用标准库；任一步不符合预期即以非零码退出。所有步骤的耗时、
状态码与关键事实写入 `evidence/p6-acceptance.json`，供 ROADMAP P6 验收引用。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EVIDENCE = REPO / "evidence" / "p6-acceptance.json"

SPEC_CONTENT = {
    "schema_version": "1.0",
    "product_name": "评审看板",
    "background": "团队需要把代码评审从群聊里搬进看板，避免遗漏与重复评论。",
    "goals": ["评审请求可创建、可认领、可关闭", "评审历史可检索"],
    "target_users": ["研发工程师", "评审负责人"],
    "requirements": [
        {
            "id": "R1",
            "kind": "functional",
            "text": "用户可以创建评审请求并指定评审人",
            "priority": "must",
            "acceptance_criteria": ["创建后列表出现新请求"],
        },
        {
            "id": "R2",
            "kind": "functional",
            "text": "用户可以认领评审请求并给出结论",
            "priority": "must",
            "acceptance_criteria": ["结论写回请求详情"],
        },
    ],
    "technical_constraints": [],
    "development_constraints": [],
    "delivery_requirements": ["交付可运行原型"],
    "acceptance_criteria": ["关键路径可用"],
    "supplemental_text": "",
    "confirmed_assumptions": [],
}


class Recorder:
    """按步骤记录 method/path/status/耗时与关键事实。"""

    def __init__(self) -> None:
        self.steps: list[dict] = []
        self._t0 = time.perf_counter()

    def add(self, step: str, method: str, path: str, status: int, facts: dict) -> None:
        now = time.perf_counter()
        self.steps.append({
            "step": step,
            "method": method,
            "path": path,
            "status": status,
            "elapsed_ms": round((now - self._t0) * 1000, 1),
            "facts": facts,
        })
        self._t0 = now

    def total_ms(self) -> float:
        return round(sum(step["elapsed_ms"] for step in self.steps), 1)


def call(
    base_url: str,
    method: str,
    path: str,
    body: dict | None = None,
    *,
    expected: int | tuple[int, ...] | None = None,
) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        base_url + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            status = response.status
            payload = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        status = error.code
        raw = error.read()
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            payload = {"raw": raw.decode("utf-8", "replace")}
    elapsed = round((time.perf_counter() - started) * 1000, 1)
    ok = expected is None or status in (expected if isinstance(expected, tuple) else (expected,))
    if not ok:
        raise SystemExit(
            f"FAIL {method} {path} -> {status} ({elapsed}ms): {json.dumps(payload, ensure_ascii=False)}"
        )
    return {"status": status, "body": payload, "elapsed_ms": elapsed}


def expect(cond: bool, message: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL {message}")


def issue_summary(report: dict) -> list[str]:
    return [f"{item['code']}@{item['path']}: {item['message']}" for item in report.get("issues", [])]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    record = Recorder()

    # ---------------- A. 端到端案例 ----------------
    print("[A1] 服务可达")
    result = call(base, "GET", "/api/v1/projects", expected=200)
    record.add("A1 服务可达", "GET", "/api/v1/projects", result["status"], {})

    print("[A2] 创建项目")
    result = call(base, "POST", "/api/v1/projects", {"name": "P6 案例：评审看板"}, expected=201)
    project_id = result["body"]["id"]
    record.add("A2 创建项目", "POST", "/api/v1/projects", result["status"], {"project_id": project_id})

    print("[A3] 保存规格（评审看板 R1-R3/N1）")
    result = call(base, "POST", f"/api/v1/projects/{project_id}/spec-revisions",
                  {"expected_revision": 0, "content": SPEC_CONTENT}, expected=201)
    spec_revision_id = result["body"]["id"]
    record.add("A3 保存规格", "POST", f"/api/v1/projects/{project_id}/spec-revisions",
               result["status"], {"spec_revision_id": spec_revision_id})

    print("[A4] TEST 模式规划（fixture=diamond）")
    result = call(base, "POST", "/api/v1/planning-runs",
                  {"spec_revision_id": spec_revision_id, "mode": "TEST",
                   "config": {"model": "configured-default", "granularity": "standard",
                              "planning_constraints": []},
                   "fixture_id": "diamond"}, expected=202)
    run_id = result["body"]["id"]
    for _ in range(60):
        run = call(base, "GET", f"/api/v1/planning-runs/{run_id}", expected=200)["body"]
        if run["status"] in ("SUCCEEDED", "NEEDS_INPUT", "FAILED"):
            break
        time.sleep(0.5)
    expect(run["status"] == "SUCCEEDED", f"规划状态 {run['status']}")
    record.add("A4 规划运行", "POST/GET", "/api/v1/planning-runs", 200,
               {"run_id": run_id, "tasks": len(run["proposal"]["tasks"])})

    print("[A5] 保存计划版本")
    result = call(base, "POST", f"/api/v1/projects/{project_id}/plans",
                  {"spec_revision_id": spec_revision_id, "planning_run_id": run["id"],
                   "tasks": run["proposal"]["tasks"], "confirmed_assumption_ids": []},
                  expected=201)
    revision_id = result["body"]["revision"]["id"]
    expect(result["body"]["revision"]["validation_report"]["valid"], "计划校验应通过")
    record.add("A5 保存计划版本", "POST", f"/api/v1/projects/{project_id}/plans",
               result["status"], {"plan_revision_id": revision_id})

    print("[A6] 生成工作流草案（deterministic，不调模型）")
    result = call(base, "POST", f"/api/v1/projects/{project_id}/workflow-plans",
                  {"plan_revision_id": revision_id, "mode": "deterministic"}, expected=200)
    draft = result["body"]["draft"]
    definition = result["body"]["definition"]
    record.add("A6 草案生成", "POST", f"/api/v1/projects/{project_id}/workflow-plans",
               result["status"], {
                   "nodes": [node["node_id"] for node in definition["nodes"]],
                   "modules": [m["module_id"] for m in definition.get("modules", [])],
                   "valid": result["body"]["validation_report"]["valid"],
               })

    print("[A7] 应用草案为工作流草稿")
    result = call(base, "POST", f"/api/v1/projects/{project_id}/workflow-plan-drafts/apply",
                  {"plan_revision_id": revision_id, "draft": draft, "name": "P6 案例"}, expected=201)
    workflow_id = result["body"]["id"]
    draft_revision = result["body"]["revision"]
    record.add("A7 应用草案", "POST", f"/api/v1/projects/{project_id}/workflow-plan-drafts/apply",
               result["status"], {"workflow_id": workflow_id, "revision": draft_revision})

    print("[A8] 人工修改：挂载能力 → 非法删除被拒 → 合法重命名应用")
    current = call(base, "GET", f"/api/v1/workflows/{workflow_id}", expected=200)["body"]
    editable = [node for node in current["definition"]["nodes"]
                if node["type"] in ("task", "subflow")]
    expect(editable, "生成的工作流应有可编辑节点")
    subflow = editable[0]

    wired = json.loads(json.dumps(current["definition"], ensure_ascii=False))
    wired["resource_bindings"] = [
        {"binding_id": f"bind-{node['node_id']}", "node_id": node["node_id"],
         "kind": "tool", "ref": "review-tool"}
        for node in editable
    ]
    saved = call(base, "PUT", f"/api/v1/workflows/{workflow_id}",
                 {"expected_revision": current["revision"], "definition": wired}, expected=200)
    wired_revision = saved["body"]["revision"]
    record.add("A8a 挂载能力并保存", "PUT", f"/api/v1/workflows/{workflow_id}",
               saved["status"], {"revision": wired_revision, "bindings": len(wired["resource_bindings"]),
                                 "elapsed_ms": saved["elapsed_ms"]})
    bad_ops = [{"op": "remove_node", "scope": "main", "node_id": subflow["node_id"]}]
    bad = call(base, "POST", f"/api/v1/workflows/{workflow_id}/patch/preview",
               {"workflow_id": workflow_id, "expected_revision": wired_revision,
                "operations": bad_ops, "rationale": "验收：缺相邻边声明的删除应被标记"}, expected=200)
    bad_codes = [item["code"] for item in bad["body"].get("issues_added", [])]
    expect("PATCH_OPERATION_FAILED" in bad_codes, "非法删除应有可读缺陷")
    rejected = call(base, "POST", f"/api/v1/workflows/{workflow_id}/patch",
                    {"workflow_id": workflow_id, "expected_revision": wired_revision,
                     "operations": bad_ops, "rationale": "验收：应用失败应整体不落库"}, expected=422)
    still = call(base, "GET", f"/api/v1/workflows/{workflow_id}", expected=200)["body"]
    expect(still["revision"] == wired_revision, "失败 patch 不应改变版本")
    record.add("A8b 非法 patch 被拒", "POST", f"/api/v1/workflows/{workflow_id}/patch",
               rejected["status"], {
                   "error": rejected["body"]["error"]["code"],
                   "issues": [item["code"] for item in rejected["body"]["error"]["issues"]],
                   "revision_unchanged": still["revision"],
                   "elapsed_ms": rejected["elapsed_ms"],
               })

    new_name = f"{subflow['name']}（人工改名）"
    ops = [{"op": "rename_node", "scope": "main", "node_id": subflow["node_id"], "name": new_name}]
    preview = call(base, "POST", f"/api/v1/workflows/{workflow_id}/patch/preview",
                   {"workflow_id": workflow_id, "expected_revision": wired_revision,
                    "operations": ops, "rationale": "验收：人工重命名一个模块节点"}, expected=200)
    record.add("A8c patch 预览", "POST", f"/api/v1/workflows/{workflow_id}/patch/preview",
               preview["status"], {
                   "before": preview["body"]["before"],
                   "after": preview["body"]["after"],
                   "issues_added": preview["body"]["issues_added"],
               })
    applied = call(base, "POST", f"/api/v1/workflows/{workflow_id}/patch",
                   {"workflow_id": workflow_id, "expected_revision": wired_revision,
                    "operations": ops, "rationale": "验收：人工重命名一个模块节点"}, expected=200)
    after_patch_revision = applied["body"]["revision"]
    record.add("A8d patch 应用", "POST", f"/api/v1/workflows/{workflow_id}/patch",
               applied["status"], {"revision": after_patch_revision, "ops": len(ops)})

    print("[A9] 冻结版本")
    result = call(base, "POST", f"/api/v1/workflows/{workflow_id}/versions",
                  {"expected_revision": after_patch_revision, "name": "P6 冻结版本"}, expected=201)
    version_id = result["body"]["id"]
    execution_ready = result["body"]["validation_report"]["readiness"]["execution_ready"]
    record.add("A9 冻结版本", "POST", f"/api/v1/workflows/{workflow_id}/versions",
               result["status"], {"version_id": version_id, "execution_ready": execution_ready})

    print("[A10] 执行交接（同一版本+同一输入只接受一次）")
    capabilities = call(base, "GET", "/api/v1/execution-capabilities", expected=200)["body"]
    version = call(base, "GET", f"/api/v1/workflow-versions/{version_id}", expected=200)["body"]
    inputs = {str(item["id"]): "P6 案例输入" for item in version["definition"].get("inputs", [])
              if item.get("required")}
    result = call(base, "POST", "/api/v1/executions",
                  {"version_id": version_id, "inputs": inputs}, expected=201)
    receipt = result["body"]
    again = call(base, "POST", "/api/v1/executions", {"version_id": version_id, "inputs": inputs},
                 expected=201)["body"]
    expect(again["id"] == receipt["id"], "重复交接应返回同一回执")
    history = call(base, "GET", f"/api/v1/workflow-versions/{version_id}/executions", expected=200)["body"]
    record.add("A10 执行交接", "POST", "/api/v1/executions", result["status"], {
        "receipt_id": receipt["id"], "run_id": receipt["run_id"],
        "status": receipt["status"], "history": len(history["items"]),
        "executor": capabilities,
    })

    # ---------------- B. 回归演练 ----------------
    print("[B1] 保存冲突（过期 expected_revision → 409 可读错误）")
    definition_now = call(base, "GET", f"/api/v1/workflows/{workflow_id}", expected=200)["body"]["definition"]
    conflict = call(base, "PUT", f"/api/v1/workflows/{workflow_id}",
                    {"expected_revision": 1, "definition": definition_now}, expected=409)
    record.add("B1 保存冲突", "PUT", f"/api/v1/workflows/{workflow_id}", conflict["status"], {
        "error": conflict["body"]["error"]["code"],
        "message": conflict["body"]["error"]["message"],
    })

    print("[B2] 校验失败（孤立节点 → 422 可读缺陷）")
    broken = json.loads(json.dumps(definition_now, ensure_ascii=False))
    broken["nodes"].append({
        "node_id": "orphan-1", "type": "task", "name": "孤立任务",
        "config": {"description": "验收用", "assigned_role": "dev", "priority": "medium",
                    "deliverables": [{"id": "D-01", "text": "评审记录"}],
                    "acceptance_criteria": ["评审结论写回"]},
        "inputs": [{"port": "in"}], "outputs": [{"port": "result"}],
    })
    invalid = call(base, "PUT", f"/api/v1/workflows/{workflow_id}",
                   {"expected_revision": after_patch_revision, "definition": broken}, expected=422)
    invalid_issues = [item["code"] for item in invalid["body"]["error"]["issues"]]
    expect(invalid_issues, "校验失败应有可读缺陷")
    record.add("B2 校验失败", "PUT", f"/api/v1/workflows/{workflow_id}", invalid["status"], {
        "error": invalid["body"]["error"]["code"], "issues": invalid_issues,
    })

    print("[B3] 恢复（冻结版本覆盖草稿，CAS revision+1）")
    restored = call(base, "POST", f"/api/v1/workflows/{workflow_id}/restore",
                    {"version_id": version_id, "expected_revision": after_patch_revision},
                    expected=200)
    restored_nodes = [node["node_id"] for node in restored["body"]["definition"]["nodes"]]
    expect(restored["body"]["revision"] == after_patch_revision + 1, "恢复后 revision 应 +1")
    expect(subflow["node_id"] in restored_nodes, "恢复应回到冻结定义")
    record.add("B3 恢复", "POST", f"/api/v1/workflows/{workflow_id}/restore", restored["status"], {
        "revision": restored["body"]["revision"], "nodes": restored_nodes,
    })

    print("[B4] 导出 → 导入（身份重算）")
    bundle = call(base, "GET", f"/api/v1/workflows/{workflow_id}/export", expected=200)["body"]
    imported = call(base, "POST", f"/api/v1/projects/{project_id}/workflows/import",
                    {"definition": bundle["definition"], "name": "P6 导入副本"}, expected=201)
    imported_nodes = [node["node_id"] for node in imported["body"]["definition"]["nodes"]]
    expect(imported_nodes == restored_nodes, "导入副本节点应一致")
    expect(imported["body"]["id"] != workflow_id, "导入副本应有新身份")
    record.add("B4 导出/导入", "GET/POST", f"/api/v1/workflows/{workflow_id}/export", 201, {
        "source_nodes": len(restored_nodes), "imported_id": imported["body"]["id"],
    })

    print("[B5] 布局独立 CAS（过期版本 → 409）")
    call(base, "PUT", f"/api/v1/workflows/{workflow_id}/layout",
         {"expected_revision": 0, "positions": {}, "viewport": {"x": 0, "y": 0, "zoom": 1}},
         expected=200)
    layout_conflict = call(base, "PUT", f"/api/v1/workflows/{workflow_id}/layout",
                           {"expected_revision": 0, "positions": {},
                            "viewport": {"x": 0, "y": 0, "zoom": 1}}, expected=409)
    record.add("B5 布局冲突", "PUT", f"/api/v1/workflows/{workflow_id}/layout",
               layout_conflict["status"], {"error": layout_conflict["body"]["error"]["code"]})

    # ---------------- 证据落盘 ----------------
    summary = {
        "case": "P6 完整案例验收（评审看板）",
        "base_url": base,
        "steps": record.steps,
        "totals": {
            "elapsed_ms": record.total_ms(),
            "model_calls": 0,
            "manual_edits": len(ops) + len(wired["resource_bindings"]),
            "intended_failures": 4,
            "note": "规划/生成全部使用 TEST fixture 与 deterministic 模式，未调用真实模型；"
                    "人工修改=4 个能力挂载 + 1 次重命名；预期失败=非法 patch、保存冲突、校验失败、布局冲突",
        },
    }
    EVIDENCE.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PASS P6 案例验收通过，证据已写入 {EVIDENCE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
