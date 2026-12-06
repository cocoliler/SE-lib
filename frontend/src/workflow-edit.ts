import type {
  ControlEdge, DataBinding, ExecutionPolicy, NodeSpec, ResourceBinding, WorkflowDefinition, WorkflowPatch,
} from './api/generated/contracts';
import type { WorkflowNode, WorkflowScope } from './workflow';

/**
 * 工作流编辑的纯函数层（P3）：只改 `WorkflowDefinition` 的结构与配置，
 * 不碰布局、不发请求。所有函数都返回新对象，便于撤销与单测。
 *
 * 主画布与模块共用同一组函数：`scopeId === 'main'` 改 `definition.nodes/edges`，
 * 否则改 `definition.modules[i]`，缺陷 `path` 由服务端按同一层级计算。
 */

export type ConnectCheck = { ok: true } | { ok: false; reason: string };

function withScope(
  definition: WorkflowDefinition,
  scopeId: string,
  update: (nodes: WorkflowNode[], edges: ControlEdge[]) => { nodes: WorkflowNode[]; edges: ControlEdge[] },
): WorkflowDefinition {
  if (scopeId === 'main') {
    const next = update(definition.nodes, definition.edges);
    return { ...definition, nodes: next.nodes, edges: next.edges };
  }
  let found = false;
  const modules = (definition.modules ?? []).map((module) => {
    if (module.module_id !== scopeId) return module;
    found = true;
    const next = update(module.nodes, module.edges);
    return { ...module, nodes: next.nodes, edges: next.edges };
  });
  return found ? { ...definition, modules } : definition;
}

function edgeKey(edge: Pick<ControlEdge, 'source_node_id' | 'source_port' | 'target_node_id' | 'target_port'>): string {
  return [edge.source_node_id, edge.source_port, edge.target_node_id, edge.target_port].join('\u0000');
}

export function addNode(definition: WorkflowDefinition, scopeId: string, node: WorkflowNode): WorkflowDefinition {
  return withScope(definition, scopeId, (nodes, edges) => ({ nodes: [...nodes, node], edges }));
}

/** 删除节点时同时清掉相邻连线与引用它的数据绑定，避免留下悬空引用。 */
export function deleteNodes(
  definition: WorkflowDefinition, scopeId: string, nodeIds: string[],
): WorkflowDefinition {
  const removed = new Set(nodeIds);
  const stripBindings = (definition: WorkflowDefinition): WorkflowDefinition => {
    const bindings = (definition.data_bindings ?? []).filter(
      (binding) => !removed.has(binding.target.node_id)
        && !(binding.source.kind === 'node_output' && removed.has(binding.source.node_id)),
    );
    return { ...definition, data_bindings: bindings };
  };
  const scoped = withScope(definition, scopeId, (nodes, edges) => ({
    nodes: nodes.filter((node) => !removed.has(node.node_id)),
    edges: edges.filter((edge) => !removed.has(edge.source_node_id) && !removed.has(edge.target_node_id)),
  }));
  if (scopeId === 'main') return stripBindings(scoped);
  const modules = (scoped.modules ?? []).map((module) => module.module_id === scopeId
    ? {
        ...module,
        data_bindings: (module.data_bindings ?? []).filter(
          (binding) => !removed.has(binding.target.node_id)
            && !(binding.source.kind === 'node_output' && removed.has(binding.source.node_id)),
        ),
      }
    : module);
  return { ...scoped, modules };
}

export function addEdge(definition: WorkflowDefinition, scopeId: string, edge: ControlEdge): WorkflowDefinition {
  return withScope(definition, scopeId, (nodes, edges) => {
    const key = edgeKey(edge);
    if (edges.some((item) => edgeKey(item) === key)) return { nodes, edges };
    return { nodes, edges: [...edges, edge] };
  });
}

export function deleteEdges(
  definition: WorkflowDefinition, scopeId: string, edgesToRemove: ControlEdge[],
): WorkflowDefinition {
  const keys = new Set(edgesToRemove.map(edgeKey));
  return withScope(definition, scopeId, (nodes, edges) => ({
    nodes,
    edges: edges.filter((edge) => !keys.has(edgeKey(edge))),
  }));
}

export function setNodeConfig(
  definition: WorkflowDefinition, scopeId: string, nodeId: string, config: Record<string, unknown>,
): WorkflowDefinition {
  return withScope(definition, scopeId, (nodes, edges) => ({
    nodes: nodes.map((node) => node.node_id === nodeId
      ? ({ ...node, config } as WorkflowNode)
      : node),
    edges,
  }));
}

/** 锁定/解锁节点；锁定后画布与检查器都不允许改动它。 */
export function setNodeLocked(
  definition: WorkflowDefinition, scopeId: string, nodeId: string, locked: boolean,
): WorkflowDefinition {
  return withScope(definition, scopeId, (nodes, edges) => ({
    nodes: nodes.map((node) => node.node_id === nodeId
      ? ({ ...node, locked } as WorkflowNode)
      : node),
    edges,
  }));
}

/** 节点是否被锁定；旧草稿没有该字段时按未锁定处理。 */
export function isNodeLocked(node: WorkflowNode): boolean {
  return Boolean((node as { locked?: boolean }).locked);
}

/** 读取节点持久化的字段锁；旧草稿没有该字段时返回空数组。 */
export function lockedFieldsOf(node: WorkflowNode): string[] {
  const value = (node as { locked_fields?: string[] }).locked_fields;
  return Array.isArray(value) ? value : [];
}

/** 写入字段锁；去重并保持顺序，空数组时删除该键以保持旧草稿形状。 */
export function setNodeLockedFields(
  definition: WorkflowDefinition, scopeId: string, nodeId: string, fields: string[],
): WorkflowDefinition {
  const unique = [...new Set(fields.map((item) => item.trim()).filter(Boolean))];
  return withScope(definition, scopeId, (nodes, edges) => ({
    nodes: nodes.map((node) => {
      if (node.node_id !== nodeId) return node;
      const next = { ...node } as WorkflowNode & { locked_fields?: string[] };
      if (unique.length) next.locked_fields = unique;
      else delete next.locked_fields;
      return next;
    }),
    edges,
  }));
}

/** 读取节点执行策略；旧草稿没有该字段时返回空策略对象。 */
export function executionPolicyOf(node: WorkflowNode): ExecutionPolicy {
  return (node as { execution_policy?: ExecutionPolicy }).execution_policy ?? {};
}

/**
 * 写入节点执行策略（超时/重试/权限/预算）。
 *
 * 只做「合并 + 归一化」：取值域与契约 `ExecutionPolicy` 对齐（超时 > 0、
 * 重试 0–5、预算 > 0），避免前端写出保存不下来的草稿；
 * 权限列表原样保留，是否与实际资源匹配仍由后端校验器裁决。
 *
 * 合并语义按「键是否出现」判断，而不是按值是否为 undefined：
 * - 键不出现 → 保留旧值（局部更新）；
 * - 键出现且为 null → 清空该字段；
 * - 键出现且为非正数 → 同样清空（契约不接受非正值）。
 */
export function setNodeExecutionPolicy(
  definition: WorkflowDefinition, scopeId: string, nodeId: string, patch: Partial<ExecutionPolicy>,
): WorkflowDefinition {
  return withScope(definition, scopeId, (nodes, edges) => ({
    nodes: nodes.map((node) => {
      if (node.node_id !== nodeId) return node;
      const current = executionPolicyOf(node);
      const next: ExecutionPolicy = { ...current, ...patch };
      if ('timeout_s' in patch) {
        if (patch.timeout_s === null || patch.timeout_s === undefined || patch.timeout_s <= 0) {
          delete next.timeout_s;
        }
      }
      if ('budget_tokens' in patch) {
        if (patch.budget_tokens === null || patch.budget_tokens === undefined || patch.budget_tokens <= 0) {
          delete next.budget_tokens;
        }
      }
      if ('permission' in patch) next.permission = patch.permission ?? [];
      if ('retry' in patch) {
        next.retry = patch.retry === undefined || patch.retry === null
          ? 0 : Math.min(5, Math.max(0, Math.round(patch.retry)));
      } else if (next.retry === undefined) {
        next.retry = 0;
      }
      return { ...node, execution_policy: next } as WorkflowNode;
    }),
    edges,
  }));
}

/** 字段类型词表；与后端 `constants.FIELD_TYPES` 对齐。 */
export const FIELD_TYPES = ['any', 'text', 'document', 'object', 'number', 'boolean'] as const;

/** 执行权限作用域清单；与后端 `constants.EXECUTION_PERMISSIONS` 对齐。 */
export const EXECUTION_PERMISSIONS = [
  'fs_read', 'fs_write', 'net_fetch', 'model_invoke', 'tool_invoke',
] as const;

/**
 * 解析「字段名[:类型]」列表。
 *
 * 类型是可选注解：写明了类型才写进 `field_types`。
 * 类型不在词表内也照实保留，由服务端校验器报「未知类型」，
 * 前端不擅自改写用户写下的类型。
 */
export function parseFieldSpec(raw: string): { fields: string[]; types: Record<string, string> } {
  const fields: string[] = [];
  const types: Record<string, string> = {};
  const parts = raw.split(/[,，;；\s]+/).map((item) => item.trim()).filter(Boolean);
  for (const part of parts) {
    const [name, type] = part.split(':').map((item) => item.trim());
    if (!name) continue;
    if (!fields.includes(name)) fields.push(name);
    if (type) types[name] = type;
  }
  return { fields, types };
}

/** 写端口字段与类型注解：类型只保留仍在字段清单里的条目。 */
function portFields(port: { fields?: string[]; field_types?: Record<string, string> },
                    fields: string[], types: Record<string, string>) {
  const kept = Object.entries(port.field_types ?? {}).filter(([name]) => fields.includes(name));
  const merged = { ...Object.fromEntries(kept), ...types };
  const next = { ...port, fields } as { fields?: string[]; field_types?: Record<string, string> };
  // 没有类型注解时不写这个键，保持草稿 JSON 与旧版本一致。
  if (Object.keys(merged).length > 0) next.field_types = merged;
  else delete next.field_types;
  return next;
}

/** 声明输入端口字段；声明后服务端开始检查绑定目标是否存在。 */
export function setInputFields(
  definition: WorkflowDefinition, scopeId: string, nodeId: string, port: string,
  fields: string[], types: Record<string, string> = {},
): WorkflowDefinition {
  return withScope(definition, scopeId, (nodes, edges) => ({
    nodes: nodes.map((node) => {
      if (node.node_id !== nodeId) return node;
      const inputs = node.inputs ?? [];
      if (!inputs.some((item) => item.port === port)) return node;
      return { ...node, inputs: inputs.map((item) => (item.port === port
        ? portFields(item, fields, types)
        : item)) } as WorkflowNode;
    }),
    edges,
  }));
}

/** 声明输出端口字段；输出字段是下游数据绑定的目标契约。 */
export function setOutputFields(
  definition: WorkflowDefinition, scopeId: string, nodeId: string, port: string,
  fields: string[], types: Record<string, string> = {},
): WorkflowDefinition {
  return withScope(definition, scopeId, (nodes, edges) => ({
    nodes: nodes.map((node) => {
      if (node.node_id !== nodeId) return node;
      const outputs = node.outputs ?? [];
      if (!outputs.some((item) => item.port === port)) return node;
      return { ...node, outputs: outputs.map((item) => (item.port === port
        ? portFields(item, fields, types)
        : item)) } as WorkflowNode;
    }),
    edges,
  }));
}

/**
 * 写入工程任务的验收条件。
 *
 * 验收条件属于节点配置的一部分，但语义上是「执行策略」，检查器单独放在执行策略页签里编辑。
 */
export function setAcceptanceCriteria(
  definition: WorkflowDefinition, scopeId: string, nodeId: string, criteria: string[],
): WorkflowDefinition {
  return withScope(definition, scopeId, (nodes, edges) => ({
    nodes: nodes.map((node) => {
      if (node.node_id !== nodeId) return node;
      const config = { ...(node.config as unknown as Record<string, unknown>) };
      config.acceptance_criteria = criteria;
      return { ...node, config } as WorkflowNode;
    }),
    edges,
  }));
}

/** 当前作用域的数据/资源绑定；主画布与模块各有一份。 */
export function bindingsOf(
  definition: WorkflowDefinition, scopeId: string,
): { data: DataBinding[]; resource: ResourceBinding[] } {
  if (scopeId === 'main') {
    return {
      data: definition.data_bindings ?? [],
      resource: definition.resource_bindings ?? [],
    };
  }
  const module = (definition.modules ?? []).find((item) => item.module_id === scopeId);
  return {
    data: module?.data_bindings ?? [],
    resource: module?.resource_bindings ?? [],
  };
}

function withScopeBindings(
  definition: WorkflowDefinition, scopeId: string,
  update: (data: DataBinding[], resource: ResourceBinding[]) => {
    data: DataBinding[]; resource: ResourceBinding[];
  },
): WorkflowDefinition {
  const current = bindingsOf(definition, scopeId);
  const next = update(current.data, current.resource);
  if (scopeId === 'main') {
    return { ...definition, data_bindings: next.data, resource_bindings: next.resource };
  }
  let found = false;
  const modules = (definition.modules ?? []).map((module) => {
    if (module.module_id !== scopeId) return module;
    found = true;
    return { ...module, data_bindings: next.data, resource_bindings: next.resource };
  });
  return found ? { ...definition, modules } : definition;
}

/** 作用域内不重复的绑定 ID；主画布与模块分别编号。 */
export function nextBindingId(
  definition: WorkflowDefinition, scopeId: string, prefix = 'b',
): string {
  const scope = bindingsOf(definition, scopeId);
  const taken = new Set([...scope.data, ...scope.resource].map((item) => item.binding_id));
  for (let index = 1; index < 1000; index += 1) {
    const candidate = `${prefix}-${index}`;
    if (!taken.has(candidate)) return candidate;
  }
  return `${prefix}-${Date.now()}`;
}

/** 新增数据绑定；ID 冲突时保持原定义，避免静默覆盖。 */
export function addDataBinding(
  definition: WorkflowDefinition, scopeId: string, binding: DataBinding,
): WorkflowDefinition {
  if (bindingsOf(definition, scopeId).data.some((item) => item.binding_id === binding.binding_id)) {
    return definition;
  }
  return withScopeBindings(definition, scopeId, (data, resource) => ({
    data: [...data, binding], resource,
  }));
}

export function removeDataBinding(
  definition: WorkflowDefinition, scopeId: string, bindingId: string,
): WorkflowDefinition {
  return withScopeBindings(definition, scopeId, (data, resource) => ({
    data: data.filter((item) => item.binding_id !== bindingId), resource,
  }));
}

/** 新增资源绑定；ID 冲突时保持原定义。 */
export function addResourceBinding(
  definition: WorkflowDefinition, scopeId: string, binding: ResourceBinding,
): WorkflowDefinition {
  if (bindingsOf(definition, scopeId).resource.some((item) => item.binding_id === binding.binding_id)) {
    return definition;
  }
  return withScopeBindings(definition, scopeId, (data, resource) => ({
    data, resource: [...resource, binding],
  }));
}

export function removeResourceBinding(
  definition: WorkflowDefinition, scopeId: string, bindingId: string,
): WorkflowDefinition {
  return withScopeBindings(definition, scopeId, (data, resource) => ({
    data, resource: resource.filter((item) => item.binding_id !== bindingId),
  }));
}

/** 节点能挂载的能力类型；与后端资源绑定白名单一致。 */
export function resourceKindsFor(nodeType: string): ResourceBinding['kind'][] {
  if (nodeType === 'llm') return ['model'];
  if (nodeType === 'agent') return ['agent', 'model', 'tool'];
  if (nodeType === 'multi_agent') return ['agent'];
  if (nodeType === 'tool' || nodeType === 'task') return ['tool'];
  if (nodeType === 'knowledge_retrieval') return ['knowledge'];
  return [];
}

/** 从节点配置里抽取可挂载的能力引用；只读，不判断注册表。 */
export function configResourceRefs(node: WorkflowNode): { kind: ResourceBinding['kind']; ref: string }[] {
  const config = (node.config ?? {}) as Record<string, unknown>;
  const entries: { kind: ResourceBinding['kind']; ref: string }[] = [];
  const push = (kind: ResourceBinding['kind'], value: unknown) => {
    if (typeof value !== 'string' || !value.trim()) return;
    if (!entries.some((item) => item.kind === kind && item.ref === value.trim())) {
      entries.push({ kind, ref: value.trim() });
    }
  };
  if (node.type === 'llm') push('model', config.model_ref);
  if (node.type === 'agent') {
    push('agent', config.agent_ref);
    push('model', config.model_ref);
    const tools = config.tool_refs;
    if (Array.isArray(tools)) tools.forEach((item) => push('tool', item));
  }
  if (node.type === 'multi_agent') {
    const agents = config.agent_refs;
    if (Array.isArray(agents)) agents.forEach((item) => push('agent', item));
    push('agent', config.coordinator_ref);
  }
  if (node.type === 'tool') push('tool', config.tool_ref);
  if (node.type === 'knowledge_retrieval') push('knowledge', config.knowledge_ref);
  return entries;
}

/**
 * 按节点配置补全资源绑定：已有同 kind/ref 的显式绑定不重复添加。
 * 生成器只填 `model_ref`/`tool_refs` 时，用这个动作把"配置引用"落成"资源挂载"。
 */
export function inferResourceBindings(
  definition: WorkflowDefinition, scopeId: string, nodeId: string,
): WorkflowDefinition {
  const node = findScopeNodes(definition, scopeId).find((item) => item.node_id === nodeId);
  if (!node) return definition;
  const allowed = new Set(resourceKindsFor(node.type ?? ''));
  const existing = bindingsOf(definition, scopeId).resource;
  let next = definition;
  for (const { kind, ref } of configResourceRefs(node)) {
    if (!allowed.has(kind)) continue;
    if (existing.some((item) => item.node_id === nodeId && item.kind === kind && item.ref === ref)) continue;
    next = addResourceBinding(next, scopeId, {
      binding_id: nextBindingId(next, scopeId, 'r'),
      node_id: nodeId,
      kind,
      ref,
    });
  }
  return next;
}

export function nextNodeId(definition: WorkflowDefinition, scopeId: string, type: string): string {
  const scope = findScopeNodes(definition, scopeId);
  const taken = new Set(scope.map((node) => node.node_id));
  for (let index = 1; index < 1000; index += 1) {
    const candidate = `${type}-${index}`;
    if (!taken.has(candidate)) return candidate;
  }
  return `${type}-${Date.now()}`;
}

function findScopeNodes(definition: WorkflowDefinition, scopeId: string): WorkflowNode[] {
  if (scopeId === 'main') return definition.nodes;
  return (definition.modules ?? []).find((module) => module.module_id === scopeId)?.nodes ?? [];
}

/** 按注册表规格建节点：端口与默认配置都来自 `NodeSpec`，不在这里另写一份。 */
export function blankNode(spec: NodeSpec, nodeId: string): WorkflowNode {
  const config = { ...(spec.default_config ?? {}) };
  const inputs = spec.input_ports.map((port) => ({ port, fields: [] }));
  const outputs = spec.output_ports.map((port) => ({ port, fields: [] }));
  return {
    node_id: nodeId,
    type: spec.type,
    name: spec.display_name,
    task_refs: [],
    requirement_refs: [],
    inputs,
    outputs,
    config,
  } as unknown as WorkflowNode;
}

/** 连线前置校验：端点存在、端口属于注册表、非自连、不重复。 */
export function canConnect(
  scope: WorkflowScope, registry: NodeSpec[],
  source: string, sourcePort: string, target: string, targetPort: string,
): ConnectCheck {
  if (source === target) return { ok: false, reason: '不能连接到自身' };
  const byId = new Map(scope.nodes.map((node) => [node.node_id, node]));
  const from = byId.get(source);
  const to = byId.get(target);
  if (!from || !to) return { ok: false, reason: '连线端点不存在' };
  const specOf = (type: string | undefined) => registry.find((item) => item.type === type);
  const fromSpec = specOf(from.type);
  const toSpec = specOf(to.type);
  if (!fromSpec || !toSpec) return { ok: false, reason: '节点类型未注册' };
  const portNames = (node: WorkflowNode, spec: NodeSpec, side: 'inputs' | 'outputs'): string[] => {
    const declared = (node[side] ?? []).map((port) => port.port);
    // 旧草稿可能没写端口，此时以注册表为准，避免整张图连不上线。
    return declared.length ? declared : (side === 'inputs' ? spec.input_ports : spec.output_ports);
  };
  const outputs = portNames(from, fromSpec, 'outputs');
  const inputs = portNames(to, toSpec, 'inputs');
  if (!outputs.includes(sourcePort)) return { ok: false, reason: `${from.node_id} 没有输出端口 ${sourcePort}` };
  if (!inputs.includes(targetPort)) return { ok: false, reason: `${to.node_id} 没有输入端口 ${targetPort}` };
  if (scope.edges.some((edge) => edgeKey({
    source_node_id: source, source_port: sourcePort, target_node_id: target, target_port: targetPort,
  }) === edgeKey(edge))) {
    return { ok: false, reason: '这条连线已存在' };
  }
  return { ok: true };
}

export function connectEdge(source: string, sourcePort: string, target: string, targetPort: string): ControlEdge {
  return {
    source_node_id: source,
    source_port: sourcePort,
    target_node_id: target,
    target_port: targetPort,
  };
}

/**
 * 在既有连线上插入节点：拆掉原边，接成 源→新节点→目标。
 *
 * 端口归属固定：源节点仍用原输出端口，目标节点仍用原输入端口；
 * 新节点用自己的输入端口接上游、输出端口接下游。
 */
export function insertNodeOnEdge(
  definition: WorkflowDefinition, scopeId: string,
  edge: Pick<ControlEdge, 'source_node_id' | 'source_port' | 'target_node_id' | 'target_port'>,
  node: WorkflowNode,
): WorkflowDefinition {
  const inputs = (node.inputs ?? []).map((item) => item.port);
  const outputs = (node.outputs ?? []).map((item) => item.port);
  if (!inputs.length || !outputs.length) return definition;
  return withScope(definition, scopeId, (nodes, edges) => {
    const key = edgeKey(edge);
    if (!edges.some((item) => edgeKey(item) === key)) return { nodes, edges };
    const rest = edges.filter((item) => edgeKey(item) !== key);
    return { nodes: [...nodes, node], edges: [...rest,
      { source_node_id: edge.source_node_id, source_port: edge.source_port,
        target_node_id: node.node_id, target_port: inputs[0] },
      { source_node_id: node.node_id, source_port: outputs[0],
        target_node_id: edge.target_node_id, target_port: edge.target_port },
    ] };
  });
}

/**
 * 复制节点为独立副本：新 ID + 深拷贝配置，不复制连线。
 * 锁定状态随节点一起复制，副本与原节点行为一致。
 */
export function duplicateNode(
  definition: WorkflowDefinition, scopeId: string, nodeId: string, newId: string,
): WorkflowDefinition {
  return withScope(definition, scopeId, (nodes, edges) => {
    const source = nodes.find((node) => node.node_id === nodeId);
    if (!source || nodes.some((node) => node.node_id === newId)) return { nodes, edges };
    const copy = {
      ...source,
      node_id: newId,
      name: (source.name || newId) + ' 副本',
      inputs: (source.inputs ?? []).map((item) => ({ ...item })),
      outputs: (source.outputs ?? []).map((item) => ({ ...item })),
      config: JSON.parse(JSON.stringify(source.config ?? {})),
    } as WorkflowNode;
    return { nodes: [...nodes, copy], edges };
  });
}

/** 为复制节点生成不与作用域内既有 ID 冲突的新 ID。 */
export function nextCopyId(definition: WorkflowDefinition, scopeId: string, type: string): string {
  const taken = new Set(findScopeNodes(definition, scopeId).map((node) => node.node_id));
  for (let index = 1; index < 1000; index += 1) {
    const candidate = `${type}-copy-${index}`;
    if (!taken.has(candidate)) return candidate;
  }
  return `${type}-copy-${Date.now()}`;
}

/** AI 补丁的逐条说明；用于应用前展示“会改什么”，而不是只有 before/after 计数。 */
export function describePatchOperation(operation: WorkflowPatch['operations'][number]): string {
  const scope = operation.scope === 'main' ? '主画布' : operation.scope.replace('module:', '模块 ');
  switch (operation.op) {
    case 'add_node':
      return `${scope} · 新增 ${operation.node.type} 节点 ${operation.node.node_id}`;
    case 'update_node':
      return `${scope} · 修改 ${operation.node_id}`
        + (operation.name ? ` 名称→${operation.name}` : '')
        + (operation.config ? ` 配置字段：${Object.keys(operation.config).join('、') || '无'}` : '');
    case 'rename_node':
      return `${scope} · ${operation.node_id} 改名→${operation.name}`;
    case 'remove_node':
      return `${scope} · 删除 ${operation.node_id}（连带边 ${operation.edges?.length ?? 0} 条、绑定 ${operation.bindings?.length ?? 0} 条）`;
    case 'replace_node':
      return `${scope} · ${operation.node_id} 换类型→${operation.node_type}`;
    case 'expand_node':
      return `${scope} · ${operation.node_id} 展开为模块 ${operation.module.module_id}（${operation.module.nodes.length} 节点）`;
    case 'connect':
      return `${scope} · 连线 ${operation.edge.source_node_id}.${operation.edge.source_port} → ${operation.edge.target_node_id}.${operation.edge.target_port}`;
    case 'disconnect':
      return `${scope} · 断线 ${operation.edge.source_node_id}.${operation.edge.source_port} → ${operation.edge.target_node_id}.${operation.edge.target_port}`;
    case 'bind':
      return `${scope} · 新增${'node_id' in operation.binding ? '资源' : '数据'}绑定 ${operation.binding.binding_id}`;
    case 'unbind':
      return `${scope} · 删除${operation.binding_kind === 'resource' ? '资源' : '数据'}绑定 ${operation.binding_id}`;
    default:
      return `${scope} · 未知操作`;
  }
}
