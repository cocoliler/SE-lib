import type {
  DataBinding, Issue, Port, WorkflowDefinition, WorkflowModule,
  WorkflowValidationReport,
} from './api/generated/contracts';

/**
 * 工作流视图的纯函数层：把 `WorkflowDefinition` 拆成主画布与模块作用域，
 * 负责确定性布局、缺陷定位与节点摘要。React 组件不在这里，便于单测。
 */

export type Point = { x: number; y: number };

export type WorkflowNode = WorkflowDefinition['nodes'][number];

export type WorkflowScope = {
  id: string;
  title: string;
  nodes: WorkflowNode[];
  edges: WorkflowDefinition['edges'];
  bindings: DataBinding[];
  module: WorkflowModule | null;
};

export const nodeLabels: Record<string, string> = {
  start: '开始',
  task: '工程任务',
  llm: 'LLM',
  agent: 'Agent',
  multi_agent: '多 Agent',
  tool: '工具',
  knowledge_retrieval: '知识检索',
  code: '代码',
  http: 'HTTP 请求',
  condition: '条件分支',
  human: '人工节点',
  merge: '汇合',
  loop: '循环',
  subflow: '模块',
  end: '结束',
};

export const priorityLabels: Record<string, string> = { high: '高', medium: '中', low: '低' };

export function nodeKind(node: WorkflowNode): string {
  return node.type ?? 'task';
}

export function nodeLabel(node: WorkflowNode): string {
  return nodeLabels[nodeKind(node)] ?? nodeKind(node);
}

function configOf(node: WorkflowNode): Record<string, unknown> {
  return node.config as unknown as Record<string, unknown>;
}

function textOf(node: WorkflowNode, key: string): string {
  const value = configOf(node)[key];
  return typeof value === 'string' ? value : '';
}

export function nodeDetail(node: WorkflowNode): string {
  switch (nodeKind(node)) {
    case 'task':
      return [textOf(node, 'assigned_role'), priorityLabels[textOf(node, 'priority')] ?? textOf(node, 'priority')]
        .filter(Boolean).join(' · ');
    case 'llm':
      return textOf(node, 'model_ref');
    case 'agent':
      return textOf(node, 'agent_ref');
    case 'multi_agent': {
      const agents = configOf(node).agent_refs;
      return Array.isArray(agents) && agents.length > 0 ? agents.length + ' 个 Agent' : '';
    }
    case 'tool':
      return textOf(node, 'tool_ref');
    case 'knowledge_retrieval':
      return textOf(node, 'knowledge_ref');
    case 'condition':
      return textOf(node, 'expression');
    case 'merge':
      return textOf(node, 'strategy');
    case 'loop': {
      const moduleId = textOf(node, 'module_id');
      const mode = textOf(node, 'mode');
      const label = mode === 'for_each' ? '逐项' : (configOf(node).iterations ?? 3) + ' 次';
      return [moduleId, label].filter(Boolean).join(' · ');
    }
    case 'subflow': {
      const count = configOf(node).task_count;
      return typeof count === 'number' && count > 0 ? count + ' 个任务' : textOf(node, 'summary');
    }
    default:
      return '';
  }
}

export function subflowTarget(node: WorkflowNode): string | null {
  return nodeKind(node) === 'subflow' ? textOf(node, 'module_id') || null : null;
}

export function nodePorts(node: WorkflowNode): { inputs: Port[]; outputs: Port[] } {
  return { inputs: node.inputs ?? [], outputs: node.outputs ?? [] };
}

export function workflowScopes(definition: WorkflowDefinition): WorkflowScope[] {
  const scopes: WorkflowScope[] = [{
    id: 'main',
    title: '主工作流',
    nodes: definition.nodes,
    edges: definition.edges,
    bindings: definition.data_bindings ?? [],
    module: null,
  }];
  for (const module of definition.modules ?? []) {
    scopes.push({
      id: module.module_id,
      title: module.name,
      nodes: module.nodes,
      edges: module.edges,
      bindings: module.data_bindings ?? [],
      module,
    });
  }
  return scopes;
}

export function findScope(definition: WorkflowDefinition, scopeId: string): WorkflowScope {
  return workflowScopes(definition).find((scope) => scope.id === scopeId)
    ?? workflowScopes(definition)[0];
}

/** 作用域在 JSON Pointer 里的前缀：主画布为空，模块为 /modules/{index}。 */
export function scopePrefix(definition: WorkflowDefinition, scopeId: string): string {
  if (scopeId === 'main') return '';
  const index = (definition.modules ?? []).findIndex((module) => module.module_id === scopeId);
  return index < 0 ? '' : '/modules/' + index;
}

export function stripScopePrefix(path: string, prefix: string): string {
  if (!prefix) return path;
  if (path === prefix) return '/';
  return path.startsWith(prefix + '/') ? path.slice(prefix.length) : path;
}

export function layoutScope(scope: WorkflowScope): Record<string, Point> {
  const ids = scope.nodes.map((node) => node.node_id);
  const known = new Set(ids);
  const incoming = new Map(ids.map((id) => [id, 0]));
  const outgoing = new Map<string, string[]>(ids.map((id) => [id, []]));
  for (const edge of scope.edges) {
    if (!known.has(edge.source_node_id) || !known.has(edge.target_node_id)) continue;
    outgoing.get(edge.source_node_id)?.push(edge.target_node_id);
    incoming.set(edge.target_node_id, (incoming.get(edge.target_node_id) ?? 0) + 1);
  }

  const depth = new Map(ids.map((id) => [id, 0]));
  const ready = ids.filter((id) => incoming.get(id) === 0);
  const ordered: string[] = [];
  while (ready.length) {
    const current = ready.shift() as string;
    ordered.push(current);
    for (const next of outgoing.get(current) ?? []) {
      depth.set(next, Math.max(depth.get(next) ?? 0, (depth.get(current) ?? 0) + 1));
      const remaining = (incoming.get(next) ?? 1) - 1;
      incoming.set(next, remaining);
      if (remaining === 0) ready.push(next);
    }
  }
  // 环上节点没有进入 Kahn 队列，统一放到最后一层，保证布局仍然确定。
  const deepest = Math.max(0, ...depth.values());
  for (const id of ids) {
    if (!ordered.includes(id)) depth.set(id, deepest + 1);
  }

  const columns = new Map<number, string[]>();
  for (const id of ids) {
    const level = depth.get(id) ?? 0;
    columns.set(level, [...(columns.get(level) ?? []), id]);
  }
  const positions: Record<string, Point> = {};
  for (const [level, members] of [...columns].sort((left, right) => left[0] - right[0])) {
    members.forEach((id, index) => {
      positions[id] = { x: 40 + level * 280, y: 40 + index * 132 };
    });
  }
  return positions;
}

export function issuesForScope(
  definition: WorkflowDefinition, report: WorkflowValidationReport, scopeId: string,
): Issue[] {
  const prefix = scopePrefix(definition, scopeId);
  return [...report.errors, ...report.warnings].filter((issue) => prefix
    ? issue.path === prefix || issue.path.startsWith(prefix + '/')
    : !issue.path.startsWith('/modules/'));
}

export function scopeWarnings(
  definition: WorkflowDefinition, report: WorkflowValidationReport, scopeId: string,
): Issue[] {
  const prefix = scopePrefix(definition, scopeId);
  return report.warnings.filter((issue) => prefix
    ? issue.path === prefix || issue.path.startsWith(prefix + '/')
    : !issue.path.startsWith('/modules/'));
}

export function issueNodeId(
  issue: Issue, scope: WorkflowScope, prefix: string,
): string | null {
  const path = stripScopePrefix(issue.path, prefix);
  const nodeMatch = /^\/nodes\/(\d+)/.exec(path);
  if (nodeMatch) return scope.nodes[Number(nodeMatch[1])]?.node_id ?? null;
  const edgeMatch = /^\/edges\/(\d+)/.exec(path);
  if (edgeMatch) {
    const edge = scope.edges[Number(edgeMatch[1])];
    return edge ? edge.target_node_id || edge.source_node_id : null;
  }
  const bindingMatch = /^\/data_bindings\/(\d+)/.exec(path);
  if (bindingMatch) {
    const binding = scope.bindings[Number(bindingMatch[1])];
    return binding?.target.node_id ?? null;
  }
  return issue.task_ids[0] ?? null;
}

export function groupIssuesByNode(
  definition: WorkflowDefinition, report: WorkflowValidationReport, scope: WorkflowScope,
): Map<string, Issue[]> {
  const prefix = scopePrefix(definition, scope.id);
  const grouped = new Map<string, Issue[]>();
  for (const issue of issuesForScope(definition, report, scope.id)) {
    const nodeId = issueNodeId(issue, scope, prefix);
    if (!nodeId) continue;
    grouped.set(nodeId, [...(grouped.get(nodeId) ?? []), issue]);
  }
  return grouped;
}

export function errorCount(report: WorkflowValidationReport): number {
  return report.errors.length;
}

export function scopeErrorCount(
  definition: WorkflowDefinition, report: WorkflowValidationReport, scopeId: string,
): number {
  return issuesForScope(definition, report, scopeId).filter((issue) => issue.severity === 'error').length;
}

export function renameNode(
  definition: WorkflowDefinition, scopeId: string, nodeId: string, name: string,
): WorkflowDefinition {
  if (scopeId === 'main') {
    return { ...definition, nodes: definition.nodes.map((node) => node.node_id === nodeId ? { ...node, name } : node) };
  }
  return {
    ...definition,
    modules: (definition.modules ?? []).map((module) => module.module_id === scopeId
      ? { ...module, nodes: module.nodes.map((node) => node.node_id === nodeId ? { ...node, name } : node) }
      : module),
  };
}

export function definitionSummary(definition: WorkflowDefinition): string {
  const modules = definition.modules?.length ?? 0;
  const refs = new Set<string>();
  const collect = (nodes: WorkflowNode[]) => {
    for (const node of nodes) for (const id of node.task_refs ?? []) refs.add(id);
  };
  collect(definition.nodes);
  for (const module of definition.modules ?? []) {
    for (const id of module.task_refs ?? []) refs.add(id);
    collect(module.nodes);
  }
  const tasks = refs.size;
  return modules
    ? `${modules} 个模块 · ${tasks} 个任务`
    : `${definition.nodes.length} 个节点`;
}
