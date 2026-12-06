import assert from 'node:assert/strict';
import { test } from 'node:test';
import { build } from 'esbuild';

async function load(path) {
  const result = await build({ entryPoints: [path], bundle: true, platform: 'node', format: 'esm', write: false });
  return import('data:text/javascript;base64,' + Buffer.from(result.outputFiles[0].contents).toString('base64'));
}

const {
  workflowScopes, scopePrefix, layoutScope, issuesForScope, issueNodeId, groupIssuesByNode,
  renameNode, subflowTarget, nodeDetail, nodeLabel, definitionSummary, findScope,
} = await load('src/workflow.ts');

function taskNode(id, name = id) {
  return {
    node_id: id, type: 'task', name, task_refs: [id], requirement_refs: [],
    inputs: [{ port: 'in' }], outputs: [{ port: 'result', fields: ['doc'] }],
    config: { description: 'd', assigned_role: 'developer', priority: 'medium', deliverables: [{ id: 'doc', text: 'x' }], acceptance_criteria: ['ok'] },
  };
}

function definition() {
  const module = {
    module_id: 'mod-build', name: 'build', summary: '阶段 build',
    nodes: [
      { node_id: 'start', type: 'start', name: '开始', config: { inputs: [] } },
      taskNode('B01'),
      { node_id: 'end', type: 'end', name: '结束', config: {} },
    ],
    edges: [
      { source_node_id: 'start', target_node_id: 'B01', source_port: 'out', target_port: 'in' },
      { source_node_id: 'B01', target_node_id: 'end', source_port: 'result', target_port: 'in' },
    ],
    data_bindings: [],
    resource_bindings: [],
    task_refs: ['B01'],
  };
  return {
    workflow_id: '00000000-0000-4000-8000-000000000001',
    workflow_type: 'software_development',
    nodes: [
      { node_id: 'start', type: 'start', name: '开始', config: { inputs: [] } },
      { node_id: 'mod-build', type: 'subflow', name: 'build', config: { module_id: 'mod-build', name: 'build', summary: '阶段 build', task_count: 1 } },
      { node_id: 'end', type: 'end', name: '结束', config: {} },
    ],
    edges: [
      { source_node_id: 'start', target_node_id: 'mod-build', source_port: 'out', target_port: 'in' },
      { source_node_id: 'mod-build', target_node_id: 'end', source_port: 'result', target_port: 'in' },
    ],
    data_bindings: [],
    resource_bindings: [],
    modules: [module],
  };
}

function report() {
  return {
    valid: false,
    errors: [
      { code: 'UNREACHABLE_NODE', severity: 'error', path: '/modules/0/nodes', message: 'B01 不可达', task_ids: ['B01'], edges: [], suggestion: '' },
      { code: 'DEAD_END_PATH', severity: 'error', path: '/nodes', message: '主画布路径不完整', task_ids: ['mod-build'], edges: [], suggestion: '' },
    ],
    warnings: [
      { code: 'EXECUTOR_NOT_WIRED', severity: 'warning', path: '/modules/0', message: '未接线', task_ids: ['B01'], edges: [], suggestion: '' },
    ],
    readiness: { structure_valid: false, config_complete: false, execution_ready: false },
    coverage: { covered_ids: [], uncovered_ids: [] },
    rules_version: '1.0',
    input_hash: 'a'.repeat(64),
  };
}

test('主画布与模块拆成独立作用域', () => {
  const scopes = workflowScopes(definition());
  assert.deepEqual(scopes.map((scope) => scope.id), ['main', 'mod-build']);
  assert.equal(scopes[0].nodes.length, 3);
  assert.equal(scopes[1].nodes.length, 3);
  assert.equal(scopes[1].module.task_refs[0], 'B01');
  assert.equal(findScope(definition(), 'mod-build').title, 'build');
  assert.equal(findScope(definition(), 'missing').id, 'main');
});

test('作用域前缀与缺陷过滤不串层', () => {
  const doc = definition();
  assert.equal(scopePrefix(doc, 'main'), '');
  assert.equal(scopePrefix(doc, 'mod-build'), '/modules/0');
  const main = issuesForScope(doc, report(), 'main');
  assert.deepEqual(main.map((issue) => issue.code), ['DEAD_END_PATH']);
  const module = issuesForScope(doc, report(), 'mod-build');
  assert.deepEqual(module.map((issue) => issue.code), ['UNREACHABLE_NODE', 'EXECUTOR_NOT_WIRED']);
});

test('节点级缺陷按路径归属到具体节点', () => {
  const doc = definition();
  const module = findScope(doc, 'mod-build');
  const issues = issuesForScope(doc, report(), 'mod-build');
  assert.equal(issueNodeId(issues[0], module, '/modules/0'), 'B01');
  assert.equal(issueNodeId(issues[1], module, '/modules/0'), 'B01');
  const grouped = groupIssuesByNode(doc, report(), module);
  assert.equal(grouped.get('B01').length, 2);
});

test('布局确定、按依赖分层且不依赖输入顺序', () => {
  const doc = definition();
  const module = findScope(doc, 'mod-build');
  const first = layoutScope(module);
  const second = layoutScope(module);
  assert.deepEqual(first, second);
  assert.ok(first.start.x < first.B01.x);
  assert.ok(first.B01.x < first.end.x);
});

test('改名只改目标作用域并保留其余结构', () => {
  const doc = definition();
  const module = renameNode(doc, 'mod-build', 'B01', '实现接口');
  assert.equal(module.modules[0].nodes[1].name, '实现接口');
  assert.equal(module.nodes[1].name, 'build');
  const main = renameNode(doc, 'main', 'mod-build', '构建阶段');
  assert.equal(main.nodes[1].name, '构建阶段');
  assert.equal(main.modules[0].nodes[1].name, 'B01');
});

test('模块节点摘要、下钻目标与整体摘要', () => {
  const doc = definition();
  const subflow = doc.nodes[1];
  assert.equal(subflowTarget(subflow), 'mod-build');
  assert.equal(nodeLabel(subflow), '模块');
  assert.equal(nodeDetail(subflow), '1 个任务');
  assert.equal(definitionSummary(doc), '1 个模块 · 1 个任务');
  assert.equal(nodeDetail(taskNode('T01')), 'developer · 中');

  const loop = {
    node_id: 'L1', type: 'loop', name: '循环',
    config: { module_id: 'mod-build', mode: 'times', iterations: 4 },
    inputs: [{ port: 'in' }], outputs: [{ port: 'result' }],
  };
  assert.equal(nodeLabel(loop), '循环');
  assert.equal(nodeDetail(loop), 'mod-build · 4 次');
  assert.equal(nodeDetail({
    ...loop, config: { module_id: 'mod-build', mode: 'for_each', item_field: 'items' },
  }), 'mod-build · 逐项');
  // 循环体是模块，但不是可下钻的模块入口。
  assert.equal(subflowTarget(loop), null);
});

test('任务计数按任务 id 去重，不重复统计子流程与模块', () => {
  const doc = definition();
  doc.nodes[1] = { ...doc.nodes[1], task_refs: ['B01'] };
  assert.equal(definitionSummary(doc), '1 个模块 · 1 个任务');
});
