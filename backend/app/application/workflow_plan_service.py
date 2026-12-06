"""P2 工作流计划草案：生成、展开、预览与应用。

分工与 P1 一致：模型/调用方只负责"有哪些节点、怎么连"，结构与规则判断全部交给
`validate_workflow`。本模块做确定性的装配与事务：

* 平铺草案：`task` 节点配置从计划版本派生，任务输入自动转绑定；
* 模块化草案：`module_plan` 只给分组，模块内部 start/end、边与绑定由展开器生成，
  跨模块依赖提升为主画布上的模块边与绑定；
* 省略端口按注册表推断，多端口节点必须显式指定；
* 非 task 节点配置以 `NodeSpec.default_config` 为底座，缺必需字段时按 `config_schema`
  报字段级缺陷；`modify` 只允许在真实模型模式下把反馈交给模型；
* 预览不落库；应用要求校验通过。同一份草案重复应用是幂等的；同一计划版本、
  同一类型已有另一份草稿时，应用会用新草案覆盖它，保留草稿身份与冻结版本历史。

`workflow_id` 由草案内容、项目与计划版本散列得到，同一草案得到同一身份；客户端
不能指定身份、`input_hash` 或校验结果。覆盖已有草稿时改用该草稿的身份，保证
`definition.workflow_id` 与行 ID、`input_hash` 一致。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from pydantic import ValidationError
from sqlalchemy.orm import Session

from flowstudio_contracts import IssueCode, WorkflowPlanDraft
from flowstudio_contracts.api import (
    ApplyWorkflowPlanRequest,
    CreateWorkflowPlanRequest,
    WorkflowPlanPreview,
)
from flowstudio_contracts.base import sha256_hex
from flowstudio_contracts.node_registry import node_spec
from flowstudio_contracts.tasks import Task
from flowstudio_contracts.workflow_nodes import (
    NODE_MODELS,
    ControlEdge,
    DataBinding,
    DataTarget,
    EndConfig,
    EndNode,
    NodeOutputSource,
    NodeType,
    Port,
    SpecFieldSource,
    StartConfig,
    StartNode,
    SubflowConfig,
    SubflowNode,
    TaskConfig,
    WorkflowDefinition,
    WorkflowInput,
    WorkflowModule,
    WorkflowOutput,
    WorkflowType,
)
from flowstudio_contracts.workflow_plan import PlanModule, WorkflowPlanMode

from ..domain.capabilities import configured_capabilities
from ..domain.workflow_compiler import task_node
from ..domain.workflow_validation import validate_workflow
from ..errors import make_issue, model_failure, validation_failed
from ..persistence import repos
from ..providers.base import WorkflowPlanEngine
from .workflow_plan_builder import build_draft


def _draft_error(path: str, message: str, suggestion: str = "", *, code: IssueCode = IssueCode.INVALID_NODE_CONFIG):
    return validation_failed(message, [make_issue(code, path, message, suggestion)])


def _ordered_unique(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return ordered


def _task_config(task: Task) -> dict:
    return TaskConfig(
        description=task.description,
        assigned_role=task.assigned_role,
        priority=task.priority,
        deliverables=list(task.deliverables),
        acceptance_criteria=list(task.acceptance_criteria),
    ).model_dump(mode="json")


def _default_config(node_type: NodeType, inputs: Sequence[WorkflowInput], spec) -> dict:
    """节点配置的确定性底座：注册表默认值 + 展开器按上下文补齐的字段。"""

    config = dict(spec.default_config)
    if node_type is NodeType.START:
        config["inputs"] = [item.model_dump(mode="json") for item in inputs]
    elif node_type is NodeType.END:
        config["outputs"] = []
    elif node_type is NodeType.MERGE:
        config.setdefault("strategy", "all")
    return config


def _resolve_scope(session: Session, project_id: str, plan_revision_id):
    """返回 (plan, spec_revision, requirement_ids)；同时校验跨项目引用。"""

    repos.get_project(session, project_id)
    if plan_revision_id is None:
        raise validation_failed(
            "草案展开需要 plan_revision_id",
            [
                make_issue(
                    IssueCode.INVALID_NODE_CONFIG,
                    "/plan_revision_id",
                    "缺少计划版本",
                    "提供计划版本后再预览或应用草案",
                )
            ],
        )
    plan = repos.hydrate_plan_revision(
        session, repos.get_plan_revision_row(session, str(plan_revision_id))
    )
    spec_revision, spec_row = repos.get_spec_revision(session, str(plan.spec_revision_id))
    if spec_row.project_id != project_id:
        raise validation_failed(
            "计划版本引用的规格不属于该项目",
            [
                make_issue(
                    IssueCode.SOURCE_MISMATCH,
                    "/plan_revision_id",
                    "跨项目引用被拒绝",
                    "改用该项目下已保存的计划版本",
                )
            ],
        )
    return plan, spec_revision, [item.id for item in spec_revision.content.requirements]


def _edge_port(
    ports: Sequence[str], side: str, edge_index: int, node_id: str, provided: str | None
) -> str:
    if provided is not None:
        return provided
    if len(ports) == 1:
        return ports[0]
    detail = "没有输出端口" if side == "输出" else "没有输入端口"
    suggestion = "该节点有多个端口，必须在连线上显式指定" if ports else "改用带端口的节点类型"
    raise validation_failed(
        f"连线端口无法推断：{node_id} {detail if not ports else '有多个端口'}",
        [
            make_issue(
                IssueCode.EDGE_PORT_UNKNOWN,
                f"/draft/edges/{edge_index}",
                f"{node_id} 的{side}端口需要显式指定" if ports else f"{node_id} {detail}",
                suggestion,
                task_ids=[node_id],
            )
        ],
    )


def _build_draft_node(
    index: int,
    node,
    spec,
    config: dict,
    fields: Sequence[str],
    requirement_refs: Sequence[str],
):
    outputs = [{"port": port, "fields": []} for port in spec.output_ports]
    if fields:
        if not outputs:
            raise _draft_error(
                f"/draft/nodes/{index}",
                f"节点 {node.node_id} 没有输出端口，不能声明输出字段",
                "移除声明或改用有输出的节点",
            )
        outputs[0]["fields"] = list(fields)
    payload = {
        "node_id": node.node_id,
        "type": node.node_type.value,
        "name": node.name,
        "task_refs": list(node.task_refs),
        "requirement_refs": list(requirement_refs),
        "inputs": [{"port": port, "fields": []} for port in spec.input_ports],
        "outputs": outputs,
        "config": config,
    }
    try:
        return NODE_MODELS[node.node_type].model_validate(payload)
    except ValidationError as exc:
        required = [str(key) for key in spec.config_schema.get("required", [])]
        missing = [key for key in required if key not in config]
        if missing:
            raise validation_failed(
                f"节点 {node.node_id} 缺少必需的节点配置",
                [
                    make_issue(
                        IssueCode.INVALID_NODE_CONFIG,
                        f"/draft/nodes/{index}/config/{key}",
                        f"{node.node_type.value} 节点缺少配置字段 {key}",
                        "按节点 config_schema 在草案 config 中补齐该字段",
                        task_ids=[node.node_id],
                    )
                    for key in missing
                ],
            ) from exc
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first.get("loc", ())) or "config"
        raise _draft_error(
            f"/draft/nodes/{index}",
            f"节点 {node.node_id} 无法展开：{location}: {first.get('msg', '配置不合法')}",
            "补齐该节点类型的必需配置",
        ) from exc


def _flat_nodes(draft: WorkflowPlanDraft, tasks: dict[str, Task], workflow_inputs):
    nodes = []
    task_of_node: dict[str, Task] = {}
    by_node = {node.node_id: node for node in draft.nodes}
    for index, node in enumerate(draft.nodes):
        spec = node_spec(node.node_type)
        if node.node_type in (NodeType.SUBFLOW, NodeType.LOOP):
            raise _draft_error(
                f"/draft/nodes/{index}",
                "平铺草案不能包含模块或循环节点，请改用 module_plan 分组",
                "把任务放进 module_plan，或删除该节点",
            )
        declared = _ordered_unique(draft.declared_outputs.get(node.node_id, []))
        if node.node_type is NodeType.TASK:
            if len(node.task_refs) != 1:
                raise _draft_error(
                    f"/draft/nodes/{index}",
                    "task 节点必须且只能引用一个任务",
                    "在 task_refs 中填写计划版本里的 task_id",
                )
            task = tasks.get(node.task_refs[0])
            if task is None:
                raise _draft_error(
                    f"/draft/nodes/{index}",
                    f"引用的任务 {node.task_refs[0]} 不在该计划版本中",
                    "改用该计划里已有的 task_id",
                )
            task_of_node[node.node_id] = task
            config = _task_config(task)
            fields = _ordered_unique([item.id for item in task.deliverables] + declared)
            requirement_refs = _ordered_unique(
                list(node.requirement_refs) or list(task.source_requirement_ids)
            )
        else:
            config = {
                **_default_config(node.node_type, workflow_inputs, spec),
                **(node.config or {}),
            }
            fields = declared
            requirement_refs = list(node.requirement_refs)
        nodes.append(_build_draft_node(index, node, spec, config, fields, requirement_refs))
    return nodes, task_of_node, by_node


def _module_scopes(draft: WorkflowPlanDraft, tasks: dict[str, Task]):
    """校验 module_plan 并建立任务→模块映射。"""

    module_of_task: dict[str, str] = {}
    modules: list[PlanModule] = []
    for index, module in enumerate(draft.module_plan):
        unknown = [task_id for task_id in module.task_ids if task_id not in tasks]
        if unknown:
            raise _draft_error(
                f"/draft/module_plan/{index}",
                f"模块 {module.module_id} 引用了计划版本里不存在的任务：{', '.join(unknown)}",
                "改用该计划里已有的 task_id",
            )
        for task_id in module.task_ids:
            if task_id in module_of_task:
                raise _draft_error(
                    f"/draft/module_plan/{index}",
                    f"任务 {task_id} 同时属于模块 {module_of_task[task_id]} 与 {module.module_id}",
                    "每个任务只能归入一个模块",
                )
            module_of_task[task_id] = module.module_id
        modules.append(module)
    missing = [task_id for task_id in tasks if task_id not in module_of_task]
    if missing:
        raise _draft_error(
            "/draft/module_plan",
            f"以下任务没有归入任何模块：{', '.join(missing)}",
            "把全部任务放进 module_plan，或改用平铺草案",
        )
    return modules, module_of_task


def _module_scope(
    module: PlanModule,
    members: Sequence[Task],
    module_of_task: dict[str, str],
) -> WorkflowModule:
    inner_start = StartNode(
        node_id="start", name=f"{module.name} 开始", config=StartConfig(inputs=[]),
        outputs=[Port(port="out")],
    )
    inner_tasks = [task_node(task) for task in members]
    member_ids = {task.task_id for task in members}
    depended = {
        dependency
        for task in members
        for dependency in task.dependencies
        if dependency in member_ids
    }
    leaves = [task.task_id for task in members if task.task_id not in depended]
    inner_end = EndNode(
        node_id="end",
        name=f"{module.name} 结束",
        config=EndConfig(
            outputs=[
                WorkflowOutput(
                    id=f"out-{index}",
                    name=f"交付 {task_id}",
                    source_node_id=task_id,
                    source_field="result",
                )
                for index, task_id in enumerate(leaves, start=1)
            ]
        ),
        inputs=[Port(port="in")],
    )

    inner_edges: list[ControlEdge] = []
    inner_bindings: list[DataBinding] = []
    for task in members:
        internal = [dependency for dependency in task.dependencies if dependency in member_ids]
        if not internal:
            inner_edges.append(
                ControlEdge(source_node_id="start", target_node_id=task.task_id,
                            source_port="out", target_port="in")
            )
        for dependency in internal:
            inner_edges.append(
                ControlEdge(source_node_id=dependency, target_node_id=task.task_id,
                            source_port="result", target_port="in")
            )
    for task_id in leaves:
        inner_edges.append(
            ControlEdge(source_node_id=task_id, target_node_id="end",
                        source_port="result", target_port="in")
        )
    for task in members:
        for item in task.inputs:
            if item.kind == "spec":
                inner_bindings.append(
                    DataBinding(
                        binding_id=f"b{len(inner_bindings) + 1:02d}",
                        source=SpecFieldSource(pointer="/requirements"),
                        target=DataTarget(node_id=task.task_id, field="requirements"),
                    )
                )
                continue
            producer_module = module_of_task.get(item.task_id)
            if producer_module is None or producer_module == module.module_id:
                inner_bindings.append(
                    DataBinding(
                        binding_id=f"b{len(inner_bindings) + 1:02d}",
                        source=NodeOutputSource(node_id=item.task_id, field=item.deliverable_id),
                        target=DataTarget(node_id=task.task_id, field="input"),
                    )
                )

    return WorkflowModule(
        module_id=module.module_id,
        name=module.name,
        summary=module.summary,
        nodes=[inner_start, *inner_tasks, inner_end],
        edges=inner_edges,
        data_bindings=inner_bindings,
        resource_bindings=[],
        task_refs=[task.task_id for task in members],
    )


def _module_nodes(
    draft: WorkflowPlanDraft,
    tasks: dict[str, Task],
    workflow_inputs: Sequence[WorkflowInput],
):
    """模块化草案：主画布只保留控制节点与自动生成的 subflow 节点。"""

    modules, module_of_task = _module_scopes(draft, tasks)
    node_types: dict[str, NodeType] = {node.node_id: node.node_type for node in draft.nodes}
    for module in modules:
        node_types[module.module_id] = NodeType.SUBFLOW

    for index, node in enumerate(draft.nodes):
        if node.node_type in (NodeType.TASK, NodeType.SUBFLOW, NodeType.LOOP):
            raise _draft_error(
                f"/draft/nodes/{index}",
                "使用 module_plan 时，主画布不能再放 task、subflow 或 loop 节点",
                "任务放进 module_plan，模块节点由展开器生成；循环请手工在画布上添加",
            )
        if node.node_id in {module.module_id for module in modules}:
            raise _draft_error(
                f"/draft/nodes/{index}",
                f"节点 ID {node.node_id} 与模块 ID 冲突",
                "修改模块 ID 或节点 ID",
            )

    for module_id in draft.declared_outputs:
        if module_id not in node_types:
            raise _draft_error(
                f"/draft/declared_outputs/{module_id}",
                f"节点 {module_id} 不在草案中",
                "删除该声明或补上对应节点",
            )

    main_nodes = []
    for index, node in enumerate(draft.nodes):
        spec = node_spec(node.node_type)
        declared = _ordered_unique(draft.declared_outputs.get(node.node_id, []))
        config = {
            **_default_config(node.node_type, workflow_inputs, spec),
            **(node.config or {}),
        }
        main_nodes.append(
            _build_draft_node(index, node, spec, config, declared, node.requirement_refs)
        )

    subflow_nodes: list[SubflowNode] = []
    modules_by_id: dict[str, WorkflowModule] = {}
    for module in modules:
        members = [tasks[task_id] for task_id in module.task_ids]
        fields = _ordered_unique([item.id for task in members for item in task.deliverables])
        extra = _ordered_unique(draft.declared_outputs.get(module.module_id, []))
        fields = _ordered_unique([*fields, *extra])
        requirement_refs = _ordered_unique(
            [requirement_id for task in members for requirement_id in task.source_requirement_ids]
        )
        subflow_nodes.append(
            SubflowNode(
                node_id=module.module_id,
                name=module.name,
                task_refs=[task.task_id for task in members],
                requirement_refs=requirement_refs,
                config=SubflowConfig(
                    module_id=module.module_id,
                    name=module.name,
                    summary=module.summary,
                    task_count=len(members),
                ),
                inputs=[Port(port="in")],
                outputs=[Port(port="result", fields=fields)],
            )
        )
        modules_by_id[module.module_id] = _module_scope(module, members, module_of_task)

    edges: list[ControlEdge] = []
    seen_edges: set[tuple[str, str, str, str]] = set()

    def add_edge(source_id: str, target_id: str, source_port: str, target_port: str) -> None:
        key = (source_id, target_id, source_port, target_port)
        if key not in seen_edges:
            seen_edges.add(key)
            edges.append(
                ControlEdge(
                    source_node_id=source_id,
                    target_node_id=target_id,
                    source_port=source_port,
                    target_port=target_port,
                )
            )

    start_ids = [node.node_id for node in draft.nodes if node.node_type is NodeType.START]
    end_ids = [node.node_id for node in draft.nodes if node.node_type is NodeType.END]
    module_downstream: set[str] = set()
    for module in modules:
        upstream: list[str] = []
        for task in (tasks[task_id] for task_id in module.task_ids):
            for dependency in task.dependencies:
                producer = module_of_task.get(dependency)
                if producer is not None and producer != module.module_id and producer not in upstream:
                    upstream.append(producer)
        if not upstream:
            for start_id in start_ids:
                add_edge(start_id, module.module_id, "out", "in")
        for producer in upstream:
            module_downstream.add(producer)
            add_edge(producer, module.module_id, "result", "in")
    for module in modules:
        if module.module_id not in module_downstream:
            for end_id in end_ids:
                add_edge(module.module_id, end_id, "result", "in")

    for index, edge in enumerate(draft.edges):
        if edge.source_node_id not in node_types or edge.target_node_id not in node_types:
            missing = edge.source_node_id if edge.source_node_id not in node_types else edge.target_node_id
            raise validation_failed(
                f"连线引用了不存在的节点 {missing}",
                [
                    make_issue(
                        IssueCode.EDGE_ENDPOINT_MISSING,
                        f"/draft/edges/{index}",
                        f"节点 {missing} 不在草案中",
                        "补上节点或删除这条连线",
                        task_ids=[missing],
                    )
                ],
            )
        source_type = node_types[edge.source_node_id]
        target_type = node_types[edge.target_node_id]
        add_edge(
            edge.source_node_id,
            edge.target_node_id,
            _edge_port(
                node_spec(source_type).output_ports, "输出", index, edge.source_node_id, edge.source_port
            ),
            _edge_port(
                node_spec(target_type).input_ports, "输入", index, edge.target_node_id, edge.target_port
            ),
        )

    bindings: list[DataBinding] = list(draft.data_bindings)
    for module in modules:
        for task in (tasks[task_id] for task_id in module.task_ids):
            for item in task.inputs:
                if item.kind == "spec":
                    continue
                producer = module_of_task.get(item.task_id)
                if producer is None or producer == module.module_id:
                    continue
                bindings.append(
                    DataBinding(
                        binding_id=f"auto-{len(bindings) + 1:02d}",
                        source=NodeOutputSource(node_id=producer, field=item.deliverable_id),
                        target=DataTarget(node_id=module.module_id, field="input"),
                    )
                )

    leaf_modules = [
        module.module_id for module in modules if module.module_id not in module_downstream
    ]
    workflow_outputs = [
        WorkflowOutput(
            id=f"out-{index}",
            name=f"交付 {module_id}",
            source_node_id=module_id,
            source_field="result",
        )
        for index, module_id in enumerate(leaf_modules, start=1)
    ]
    others = [node for node in main_nodes if node.type is not NodeType.END]
    ends = [node for node in main_nodes if node.type is NodeType.END]
    return [*others, *subflow_nodes, *ends], edges, bindings, list(modules_by_id.values()), workflow_outputs


def _flat_graph(draft: WorkflowPlanDraft, tasks: dict[str, Task], workflow_inputs):
    nodes, task_of_node, by_node = _flat_nodes(draft, tasks, workflow_inputs)

    for node_id in draft.declared_outputs:
        if node_id not in by_node:
            raise _draft_error(
                f"/draft/declared_outputs/{node_id}",
                f"节点 {node_id} 不在草案中",
                "删除该声明或补上对应节点",
            )

    edges: list[ControlEdge] = []
    for index, edge in enumerate(draft.edges):
        source = by_node.get(edge.source_node_id)
        target = by_node.get(edge.target_node_id)
        if source is None or target is None:
            missing = edge.source_node_id if source is None else edge.target_node_id
            raise validation_failed(
                f"连线引用了不存在的节点 {missing}",
                [
                    make_issue(
                        IssueCode.EDGE_ENDPOINT_MISSING,
                        f"/draft/edges/{index}",
                        f"节点 {missing} 不在草案中",
                        "补上节点或删除这条连线",
                        task_ids=[missing],
                    )
                ],
            )
        source_spec = node_spec(source.node_type)
        target_spec = node_spec(target.node_type)
        edges.append(
            ControlEdge(
                source_node_id=edge.source_node_id,
                target_node_id=edge.target_node_id,
                source_port=_edge_port(
                    source_spec.output_ports, "输出", index, source.node_id, edge.source_port
                ),
                target_port=_edge_port(
                    target_spec.input_ports, "输入", index, target.node_id, edge.target_port
                ),
            )
        )

    bindings: list[DataBinding] = list(draft.data_bindings)
    covered = {(binding.target.node_id, binding.target.field) for binding in bindings}
    for node_id, task in task_of_node.items():
        for item in task.inputs:
            if item.kind == "spec":
                target_field = "requirements"
                source = SpecFieldSource(pointer="/requirements")
            else:
                target_field = "input"
                source = NodeOutputSource(node_id=item.task_id, field=item.deliverable_id)
            if (node_id, target_field) in covered:
                continue
            covered.add((node_id, target_field))
            bindings.append(
                DataBinding(
                    binding_id=f"auto-{len(bindings) + 1:02d}",
                    source=source,
                    target=DataTarget(node_id=node_id, field=target_field),
                )
            )

    task_downstream = {
        edge.source_node_id
        for edge in edges
        if edge.source_node_id in task_of_node and edge.target_node_id in task_of_node
    }
    leaves = [node_id for node_id in task_of_node if node_id not in task_downstream]
    workflow_outputs = [
        WorkflowOutput(
            id=f"out-{index}",
            name=f"交付 {node_id}",
            source_node_id=node_id,
            source_field="result",
        )
        for index, node_id in enumerate(leaves, start=1)
    ]
    return nodes, edges, bindings, [], workflow_outputs


def expand_draft(
    session: Session,
    project_id: str,
    plan_revision_id,
    draft: WorkflowPlanDraft,
    workflow_type: WorkflowType = WorkflowType.SOFTWARE_DEVELOPMENT,
    workflow_id: uuid.UUID | None = None,
):
    """展开草案并校验；返回 (definition, validation, requirement_ids)。

    `workflow_type` 参与 identity：同一草案可以分别展开成构建期与运行期草稿。
    `workflow_id` 只在覆盖既有草稿时传入：沿用该草稿的身份，让定义、行 ID 与
    `input_hash` 保持一致；不传时按内容散列生成。
    """

    plan, _, requirement_ids = _resolve_scope(session, project_id, plan_revision_id)
    tasks = {task.task_id: task for task in plan.tasks}
    workflow_inputs = list(draft.inputs) or [
        WorkflowInput(id="input-spec", name="设计规格", kind="spec_revision")
    ]

    if draft.module_plan:
        nodes, edges, bindings, modules, outputs = _module_nodes(draft, tasks, workflow_inputs)
    else:
        nodes, edges, bindings, modules, outputs = _flat_graph(draft, tasks, workflow_inputs)

    digest = sha256_hex(
        {
            "draft": draft.model_dump(mode="json"),
            "project_id": project_id,
            "plan_revision_id": str(plan_revision_id),
            "workflow_type": workflow_type.value,
        }
    )
    definition = WorkflowDefinition(
        workflow_id=workflow_id or uuid.uuid5(uuid.NAMESPACE_URL, f"flowstudio-workflow-plan:{digest}"),
        project_id=uuid.UUID(project_id),
        spec_revision_id=uuid.UUID(str(plan.spec_revision_id)),
        plan_revision_id=uuid.UUID(str(plan_revision_id)),
        workflow_type=workflow_type,
        nodes=nodes,
        edges=edges,
        data_bindings=bindings,
        resource_bindings=[],
        modules=modules,
        inputs=workflow_inputs,
        outputs=outputs,
        execution_policy={},
        revision=0,
    )
    validation = validate_workflow(
        definition,
        requirement_ids,
        capabilities=configured_capabilities(),
        executor_available=False,
    )
    return definition, validation, requirement_ids


def preview_draft(
    session: Session, project_id: str, plan_revision_id, draft: WorkflowPlanDraft,
    workflow_type: WorkflowType = WorkflowType.SOFTWARE_DEVELOPMENT,
) -> WorkflowPlanPreview:
    definition, validation, _ = expand_draft(
        session, project_id, plan_revision_id, draft, workflow_type
    )
    return WorkflowPlanPreview(draft=draft, definition=definition, validation_report=validation)


def apply_draft(
    session: Session, project_id: str, request: ApplyWorkflowPlanRequest
):
    definition, validation, requirement_ids = expand_draft(
        session, project_id, request.plan_revision_id, request.draft, request.workflow_type
    )
    if not validation.valid:
        raise validation_failed("草案未通过结构与配置校验，不能应用", validation.errors)
    # 同一份草案重复应用是幂等的：直接打开既有草稿，不再报「已经应用过」。
    if repos.workflow_exists(session, str(definition.workflow_id)):
        row = repos.get_workflow_row(session, str(definition.workflow_id))
        return repos.workflow_draft_model(row)
    existing = repos.workflow_for_plan(
        session, str(request.plan_revision_id), definition.workflow_type
    )
    if existing is not None:
        # 同一计划版本、同一类型只保留一份草稿：新草案覆盖它，沿用草稿身份，
        # 已冻结的版本历史仍挂在这个 workflow_id 上。
        definition, validation, requirement_ids = expand_draft(
            session,
            project_id,
            request.plan_revision_id,
            request.draft,
            definition.workflow_type,
            workflow_id=uuid.UUID(existing.id),
        )
        current = repos.workflow_draft_model(existing)
        # 覆盖后再次应用同一份草案：内容一致就直接返回，不再白占一个版本号。
        if current.definition.model_dump(mode="json", by_alias=True, exclude={"revision"}) == \
                definition.model_dump(mode="json", by_alias=True, exclude={"revision"}):
            return current
        return repos.save_workflow_row(
            session,
            existing,
            expected_revision=existing.revision,
            definition=definition,
            validation=validation,
            requirement_ids=requirement_ids,
            name=request.name,
        )
    row = repos.create_workflow_row(
        session,
        workflow_id=str(definition.workflow_id),
        project_id=project_id,
        spec_revision_id=str(definition.spec_revision_id) if definition.spec_revision_id else None,
        plan_revision_id=str(request.plan_revision_id),
        workflow_type=definition.workflow_type,
        name=request.name,
        definition=definition,
        validation=validation,
        requirement_ids=requirement_ids,
    )
    return repos.workflow_draft_model(row)


def generate_preview(
    session: Session,
    project_id: str,
    request: CreateWorkflowPlanRequest,
    engine: WorkflowPlanEngine,
) -> WorkflowPlanPreview:
    plan, spec_revision, _ = _resolve_scope(session, project_id, request.plan_revision_id)
    if request.mode is not WorkflowPlanMode.REAL and (
        request.previous_draft is not None or request.feedback is not None
    ):
        raise validation_failed(
            "按反馈重生成只支持真实模型模式",
            [
                make_issue(
                    IssueCode.PLAN_MODE_UNSUPPORTED,
                    "/mode",
                    "确定性展开与样例模式不能兑现人工反馈",
                    "改用 real 模式，或不带 previous_draft / feedback 重新生成",
                )
            ],
        )
    if request.mode is WorkflowPlanMode.DETERMINISTIC:
        draft = build_draft(
            plan.tasks,
            max_inline_tasks=request.max_inline_tasks,
            max_module_tasks=request.max_module_tasks,
        )
    else:
        outcome = engine.plan(
            mode=request.mode,
            spec_revision=spec_revision,
            tasks=list(plan.tasks),
            instruction=request.instruction or "",
            fixture_id=request.fixture_id,
            timeout_seconds=60,
            max_inline_tasks=request.max_inline_tasks,
            max_module_tasks=request.max_module_tasks,
            previous_draft=request.previous_draft,
            feedback=request.feedback or "",
        )
        if outcome.draft is None:
            error = outcome.error
            raise model_failure(error.message if error is not None else "模型未返回草案")
        draft = outcome.draft
    preview = preview_draft(
        session, project_id, request.plan_revision_id, draft, request.workflow_type
    )
    if request.mode is not WorkflowPlanMode.REAL or preview.validation_report.valid:
        return preview
    # 定点修复：只把校验器点名的节点与边交回模型修一次，其余保持原样。
    repaired = engine.repair(
        draft=draft,
        issues=preview.validation_report.errors,
        spec_revision=spec_revision,
        tasks=list(plan.tasks),
        timeout_seconds=60,
    )
    if repaired.draft is None:
        return preview
    return preview_draft(
        session, project_id, request.plan_revision_id, repaired.draft, request.workflow_type
    )


__all__ = [
    "apply_draft",
    "expand_draft",
    "generate_preview",
    "preview_draft",
]
