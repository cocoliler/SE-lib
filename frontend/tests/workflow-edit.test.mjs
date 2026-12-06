import assert from 'node:assert/strict';
import { test } from 'node:test';
import { build } from 'esbuild';

async function load(path) {
  const result = await build({ entryPoints: [path], bundle: true, platform: 'node', format: 'esm', write: false });
  return import('data:text/javascript;base64,' + Buffer.from(result.outputFiles[0].contents).toString('base64'));
}

const {
  addNode, deleteNodes, addEdge, deleteEdges, setNodeConfig, setInputFields,
  nextNodeId, blankNode, canConnect, connectEdge,
  insertNodeOnEdge, duplicateNode, nextCopyId, setNodeLocked, isNodeLocked,
  lockedFieldsOf, setNodeLockedFields,
  setNodeExecutionPolicy, executionPolicyOf, setOutputFields, setAcceptanceCriteria,
  parseFieldSpec, addDataBinding, removeDataBinding, addResourceBinding, removeResourceBinding,
  nextBindingId, bindingsOf, resourceKindsFor, configResourceRefs, inferResourceBindings,
  describePatchOperation,
} = await load('src/workflow-edit.ts');

const {
  emptyHistory, recordEdit, undoEdit, redoEdit, HISTORY_LIMIT,
} = await load('src/workflow-history.ts');

const binding = (id, from, to, field = 'doc') => ({
  binding_id: id,
  source: { kind: 'node_output', node_id: from, field: 'doc' },
  target: { node_id: to, field },
});

function definition() {
  return {
    workflow_id: '00000000-0000-4000-8000-000000000001',
    workflow_type: 'software_development',
    nodes: [
      { node_id: 'start', type: 'start', name: '开始', config: { inputs: [] } },
      { node_id: 'mod-build', type: 'subflow', name: 'build', config: { module_id: 'mod-build' },
        inputs: [{ port: 'in' }], outputs: [{ port: 'result' }] },
      { node_id: 'end', type: 'end', name: '结束', config: {} },
    ],
    edges: [
      { source_node_id: 'start', source_port: 'out', target_node_id: 'mod-build', target_port: 'in' },
      { source_node_id: 'mod-build', source_port: 'result', target_node_id: 'end', target_port: 'in' },
    ],
    data_bindings: [binding('b-1', 'start', 'mod-build', 'requirements')],
    modules: [{
      module_id: 'mod-build',
      name: 'build',
      nodes: [
        { node_id: 'start', type: 'start', name: '开始', config: { inputs: [] } },
        { node_id: 'B01', type: 'task', name: 'B01', task_refs: ['B01'], requirement_refs: [], inputs: [{ port: 'in' }], outputs: [{ port: 'result' }], config: { description: 'd' } },
        { node_id: 'end', type: 'end', name: '结束', config: {} },
      ],
      edges: [
        { source_node_id: 'start', source_port: 'out', target_node_id: 'B01', target_port: 'in' },
        { source_node_id: 'B01', source_port: 'result', target_node_id: 'end', target_port: 'in' },
      ],
      data_bindings: [binding('b-2', 'B01', 'end', 'report')],
      task_refs: ['B01'],
    }],
  };
}

const registry = [{
  type: 'llm', display_name: '大模型', category: 'ai', description: '', icon_key: 'llm',
  config_schema: { type: 'object', required: ['prompt'] },
  input_ports: ['in', 'context'], output_ports: ['result'],
  default_config: { prompt: '', temperature: 0.2 },
  execution_support: { executor_available: false },
}, {
  type: 'start', display_name: '开始', category: 'flow', description: '', icon_key: 'start',
  config_schema: { type: 'object' }, input_ports: [], output_ports: ['out'],
  execution_support: { executor_available: false },
}, {
  type: 'end', display_name: '结束', category: 'flow', description: '', icon_key: 'end',
  config_schema: { type: 'object' }, input_ports: ['in'], output_ports: [],
  execution_support: { executor_available: false },
}, {
  type: 'subflow', display_name: '模块', category: 'flow', description: '', icon_key: 'subflow',
  config_schema: { type: 'object', required: ['module_id'] }, input_ports: ['in'], output_ports: ['result'],
  default_config: { module_id: '' },
  execution_support: { executor_available: false },
}];

test('添加节点只改目标作用域', () => {
  const doc = definition();
  const node = blankNode(registry[0], 'llm-1');
  const inModule = addNode(doc, 'mod-build', node);
  assert.equal(inModule.modules[0].nodes.length, 4);
  assert.equal(inModule.nodes.length, 3);
  const inMain = addNode(doc, 'main', node);
  assert.equal(inMain.nodes.length, 4);
  assert.equal(inMain.modules[0].nodes.length, 3);
  assert.equal(doc.nodes.length, 3);
});

test('删除节点同时清理相邻连线与引用它的数据绑定', () => {
  const doc = definition();
  const main = deleteNodes(doc, 'main', ['mod-build']);
  assert.deepEqual(main.nodes.map((node) => node.node_id), ['start', 'end']);
  assert.deepEqual(main.edges, []);
  assert.deepEqual(main.data_bindings, []);
  assert.equal(main.modules[0].data_bindings.length, 1);

  const module = deleteNodes(doc, 'mod-build', ['B01']);
  assert.deepEqual(module.modules[0].nodes.map((node) => node.node_id), ['start', 'end']);
  assert.deepEqual(module.modules[0].edges, []);
  assert.deepEqual(module.modules[0].data_bindings, []);
  assert.equal(module.data_bindings.length, 1);
  assert.equal(module.nodes.length, 3);
});

test('连线去重并按四元组删除', () => {
  const doc = definition();
  const edge = connectEdge('start', 'out', 'end', 'in');
  const once = addEdge(doc, 'main', edge);
  assert.equal(once.edges.length, 3);
  assert.equal(addEdge(once, 'main', edge).edges.length, 3);
  assert.equal(deleteEdges(once, 'main', [edge]).edges.length, 2);
  assert.equal(once.modules[0].edges.length, 2);
});

test('配置与输入字段按节点写回且不动其他节点', () => {
  const doc = definition();
  const configured = setNodeConfig(doc, 'mod-build', 'B01', { description: '改', extra: 1 });
  assert.deepEqual(configured.modules[0].nodes[1].config, { description: '改', extra: 1 });
  assert.deepEqual(doc.modules[0].nodes[1].config, { description: 'd' });

  const declared = setInputFields(doc, 'mod-build', 'B01', 'in', ['requirements']);
  assert.deepEqual(declared.modules[0].nodes[1].inputs, [{ port: 'in', fields: ['requirements'] }]);
  // 端口不存在时不写入，避免给旧草稿凭空造出空端口列表。
  assert.equal(setInputFields(doc, 'main', 'start', 'in', ['x']).nodes[0], doc.nodes[0]);
});

test('连线前置校验覆盖自连、端点、注册表、端口与重复', () => {
  const doc = definition();
  const scope = { id: 'main', title: '主画布', nodes: doc.nodes, edges: doc.edges,
    bindings: [], resources: [], issues: [], taskRefs: [] };
  assert.equal(canConnect(scope, registry, 'start', 'out', 'start', 'out').ok, false);
  assert.equal(canConnect(scope, registry, 'start', 'out', 'missing', 'in').ok, false);
  assert.equal(canConnect(scope, registry, 'start', 'out', 'end', 'in').ok, true);
  const duplicate = canConnect(scope, registry, 'start', 'out', 'mod-build', 'in');
  assert.equal(duplicate.ok, false);
  assert.match(duplicate.reason, /已存在/);
  assert.equal(canConnect(scope, registry, 'start', 'nope', 'end', 'in').ok, false);
  assert.equal(canConnect(scope, registry, 'end', 'in', 'start', 'out').ok, false);
});

test('新节点编号跳过已占用序号', () => {
  const doc = definition();
  assert.equal(nextNodeId(doc, 'main', 'llm'), 'llm-1');
  doc.nodes.push({ node_id: 'llm-1', type: 'llm', name: 'a', config: {} });
  assert.equal(nextNodeId(doc, 'main', 'llm'), 'llm-2');
  assert.equal(nextNodeId(doc, 'mod-build', 'llm'), 'llm-1');
});

test('建节点时端口与默认配置取自注册表', () => {
  const node = blankNode(registry[0], 'llm-1');
  assert.equal(node.type, 'llm');
  assert.deepEqual(node.inputs.map((port) => port.port), ['in', 'context']);
  assert.deepEqual(node.outputs.map((port) => port.port), ['result']);
  assert.deepEqual(node.config, { prompt: '', temperature: 0.2 });
  const start = blankNode(registry[1], 'start-2');
  assert.deepEqual(start.inputs, []);
  assert.deepEqual(start.config, {});
});

test('在连线上插入节点时拆掉原边并按端口重连', () => {
  const doc = definition();
  const node = blankNode(registry[0], 'llm-9');
  const next = insertNodeOnEdge(doc, 'main',
    { source_node_id: 'start', source_port: 'out', target_node_id: 'mod-build', target_port: 'in' }, node);
  assert.equal(next.nodes.length, 4);
  assert.deepEqual(next.edges.map((item) => [item.source_node_id, item.source_port, item.target_node_id, item.target_port]), [
    ['mod-build', 'result', 'end', 'in'],
    ['start', 'out', 'llm-9', 'in'],
    ['llm-9', 'result', 'mod-build', 'in'],
  ]);
  // 原定义不受影响。
  assert.equal(doc.nodes.length, 3);
  assert.equal(doc.edges.length, 2);
  // 连线不存在时不插入。
  const missing = insertNodeOnEdge(doc, 'main',
    { source_node_id: 'x', source_port: 'out', target_node_id: 'end', target_port: 'in' }, node);
  assert.equal(missing.nodes.length, 3);
  assert.equal(missing.edges.length, 2);
});

test('复制节点生成新 ID 的独立副本且不复制连线', () => {
  const doc = definition();
  const next = duplicateNode(doc, 'main', 'mod-build', 'mod-build-copy');
  assert.equal(next.nodes.length, 4);
  const copy = next.nodes[3];
  assert.equal(copy.node_id, 'mod-build-copy');
  assert.equal(copy.name, 'build 副本');
  assert.deepEqual(copy.config, doc.nodes[1].config);
  // 配置是深拷贝，改副本不影响原节点。
  copy.config.module_id = 'changed';
  assert.equal(next.nodes[1].config.module_id, 'mod-build');
  assert.equal(next.edges.length, 2);
  // ID 冲突时拒绝复制。
  assert.equal(duplicateNode(doc, 'main', 'mod-build', 'start').nodes.length, 3);
});

test('复制节点的新 ID 跳过已占用序号', () => {
  const doc = definition();
  assert.equal(nextCopyId(doc, 'main', 'llm'), 'llm-copy-1');
  doc.nodes.push({ node_id: 'llm-copy-1', type: 'llm', name: 'a', config: {} });
  assert.equal(nextCopyId(doc, 'main', 'llm'), 'llm-copy-2');
});

test('复制锁定节点时副本同样是锁定状态', () => {
  const doc = definition();
  const locked = setNodeLocked(doc, 'main', 'mod-build', true);
  const next = duplicateNode(locked, 'main', 'mod-build', 'mod-build-copy');
  assert.equal(isNodeLocked(next.nodes[3]), true);
  assert.equal(isNodeLocked(next.nodes[1]), true);
});

test('锁定状态只是标记，不妨碍纯函数层写配置', () => {
  // 锁定是服务端补丁重放与前端交互层的约束；纯函数层保持无状态。
  const doc = definition();
  const locked = setNodeLocked(doc, 'main', 'mod-build', true);
  const configured = setNodeConfig(locked, 'main', 'mod-build', { module_id: 'x' });
  assert.equal(isNodeLocked(configured.nodes[1]), true);
  assert.equal(configured.nodes[1].config.module_id, 'x');
});

test('节点锁定状态可写可读并只影响目标节点', () => {
  const doc = definition();
  const locked = setNodeLocked(doc, 'main', 'mod-build', true);
  assert.equal(isNodeLocked(locked.nodes[1]), true);
  assert.equal(isNodeLocked(locked.nodes[0]), false);
  assert.equal(isNodeLocked(doc.nodes[1]), false);
  const unlocked = setNodeLocked(locked, 'main', 'mod-build', false);
  assert.equal(isNodeLocked(unlocked.nodes[1]), false);
  // 模块作用域独立生效。
  const inModule = setNodeLocked(doc, 'mod-build', 'B01', true);
  assert.equal(isNodeLocked(inModule.modules[0].nodes[1]), true);
  assert.equal(isNodeLocked(inModule.nodes[1]), false);
});

test('历史栈记录编辑并支持撤销与重做', () => {
  const doc = definition();
  const snap = (id) => ({ definition: { ...doc, nodes: [...doc.nodes, { node_id: id, type: 'llm', name: id, config: {} }] }, positions: {} });
  let history = emptyHistory();
  assert.deepEqual(history.past, []);
  history = recordEdit(history, snap('a'), undefined, 1000);
  history = recordEdit(history, snap('b'), undefined, 2000);
  assert.equal(history.past.length, 2);

  const undone = undoEdit(history, snap('c'));
  assert.equal(undone.snapshot.definition.nodes.length, 4);
  assert.equal(undone.history.future.length, 1);
  // 再撤销回到更早的状态。
  const undoneAgain = undoEdit(undone.history, snap('b'));
  assert.equal(undoneAgain.snapshot.definition.nodes.length, 4);
  // 没有历史时撤销返回 null。
  assert.equal(undoEdit(emptyHistory(), snap('a')).snapshot, null);

  const redone = redoEdit(undone.history, snap('b'));
  assert.equal(redone.snapshot.definition.nodes.length, 4);
  assert.equal(redoEdit(emptyHistory(), snap('a')).snapshot, null);
});

test('同键连续编辑合并为一步且新编辑清空未来', () => {
  const doc = definition();
  const snap = (id) => ({ definition: doc, positions: { [id]: { x: 1, y: 2 } } });
  let history = recordEdit(emptyHistory(), snap('a'), 'config:T1', 1000);
  history = recordEdit(history, snap('b'), 'config:T1', 1200);
  assert.equal(history.past.length, 1, '合并窗口内的同键编辑只留一条');
  history = recordEdit(history, snap('c'), 'config:T1', 3000);
  assert.equal(history.past.length, 2, '超出窗口后另记一步');

  const undone = undoEdit(history, snap('d'));
  assert.equal(undone.history.future.length, 1);
  const edited = recordEdit(undone.history, snap('e'), undefined, 4000);
  assert.equal(edited.future.length, 0, '撤销后的新编辑清空重做栈');
});

test('历史上限固定，超出后丢弃最旧记录', () => {
  const doc = definition();
  let history = emptyHistory();
  for (let index = 0; index < HISTORY_LIMIT + 5; index += 1) {
    history = recordEdit(history, { definition: doc, positions: {} }, undefined, 1000 + index);
  }
  assert.equal(history.past.length, HISTORY_LIMIT);
});

test('撤销后可重做到撤销前的状态', () => {
  const doc = definition();
  const before = { definition: doc, positions: { 'main:start': { x: 1, y: 1 } } };
  const after = {
    definition: { ...doc, nodes: [...doc.nodes, { node_id: 'llm-1', type: 'llm', name: 'a', config: {} }] },
    positions: { 'main:start': { x: 2, y: 2 } },
  };
  const history = recordEdit(emptyHistory(), before, undefined, 1000);
  const undone = undoEdit(history, after);
  assert.equal(undone.snapshot.definition.nodes.length, 3);
  assert.deepEqual(undone.snapshot.positions, { 'main:start': { x: 1, y: 1 } });
  const redone = redoEdit(undone.history, undone.snapshot);
  assert.equal(redone.snapshot.definition.nodes.length, 4);
  assert.deepEqual(redone.snapshot.positions, { 'main:start': { x: 2, y: 2 } });
});

test('撤销后清空合并键，新编辑不会与旧条目合并', () => {
  const doc = definition();
  const snap = () => ({ definition: doc, positions: {} });
  let history = recordEdit(emptyHistory(), snap(), 'config:T1', 1000);
  history = recordEdit(history, snap(), 'config:T1', 1200);
  assert.equal(history.past.length, 1);
  const undone = undoEdit(history, snap());
  assert.equal(undone.history.lastKey, null);
  const edited = recordEdit(undone.history, snap(), 'config:T1', 1400);
  assert.equal(edited.past.length, 1, '撤销后的同键编辑另记一步');
  assert.equal(edited.future.length, 0);
});

test('执行策略按节点合并写入且不丢旧字段', () => {
  const doc = definition();
  const first = setNodeExecutionPolicy(doc, 'main', 'mod-build', {
    timeout_s: 30, retry: 2, permission: ['repo.write'], budget_tokens: 1000,
  });
  const policy = executionPolicyOf(first.nodes[1]);
  assert.equal(policy.timeout_s, 30);
  assert.equal(policy.retry, 2);
  assert.deepEqual(policy.permission, ['repo.write']);
  assert.equal(policy.budget_tokens, 1000);
  // 旧草稿没有该字段时读成空策略。
  assert.deepEqual(executionPolicyOf(doc.nodes[1]), {});

  // 只改一个字段时其余字段保留。
  const second = setNodeExecutionPolicy(first, 'main', 'mod-build', { retry: 4 });
  const merged = executionPolicyOf(second.nodes[1]);
  assert.equal(merged.retry, 4);
  assert.equal(merged.timeout_s, 30);
  assert.deepEqual(merged.permission, ['repo.write']);

  // 模块作用域独立生效。
  const inModule = setNodeExecutionPolicy(doc, 'mod-build', 'B01', { timeout_s: 5 });
  assert.equal(executionPolicyOf(inModule.modules[0].nodes[1]).timeout_s, 5);
  assert.deepEqual(executionPolicyOf(inModule.nodes[1]), {});
});

test('执行策略按契约夹紧取值域并支持清空', () => {
  const doc = definition();
  // 重试超出 0–5 被夹到 5；非正超时与非正预算直接清掉。
  const clamped = setNodeExecutionPolicy(doc, 'main', 'mod-build', {
    timeout_s: -1, retry: 9, budget_tokens: 0,
  });
  const policy = executionPolicyOf(clamped.nodes[1]);
  assert.equal(policy.retry, 5);
  assert.equal(policy.timeout_s, undefined);
  assert.equal(policy.budget_tokens, undefined);

  // 传 null 表示清空已有值。
  const filled = setNodeExecutionPolicy(doc, 'main', 'mod-build', { timeout_s: 12, budget_tokens: 50 });
  const cleared = setNodeExecutionPolicy(filled, 'main', 'mod-build', { timeout_s: null, budget_tokens: null });
  const after = executionPolicyOf(cleared.nodes[1]);
  assert.equal(after.timeout_s, undefined);
  assert.equal(after.budget_tokens, undefined);
});

test('输出端口字段可声明且端口不存在时不写入', () => {
  const doc = definition();
  const next = setOutputFields(doc, 'main', 'mod-build', 'result', ['report', 'logs']);
  assert.deepEqual(next.nodes[1].outputs, [{ port: 'result', fields: ['report', 'logs'] }]);
  // 端口不存在时保持原样。
  const unchanged = setOutputFields(doc, 'main', 'mod-build', 'nope', ['x']);
  assert.deepEqual(unchanged.nodes[1].outputs, doc.nodes[1].outputs);
});

test('验收条件写回节点配置且不丢其他配置项', () => {
  const doc = definition();
  const next = setAcceptanceCriteria(doc, 'main', 'mod-build', ['通过单测', '接口冒烟通过']);
  assert.deepEqual(next.nodes[1].config.acceptance_criteria, ['通过单测', '接口冒烟通过']);
  assert.equal(next.nodes[1].config.module_id, 'mod-build');
  // 原定义不受影响。
  assert.equal(doc.nodes[1].config.acceptance_criteria, undefined);
});

test('字段规格解析出名称与可选类型', () => {
  assert.deepEqual(parseFieldSpec('doc, log:text'), { fields: ['doc', 'log'], types: { log: 'text' } });
  // 没有类型时只给字段名。
  assert.deepEqual(parseFieldSpec('a b'), { fields: ['a', 'b'], types: {} });
  // 类型不在词表内也照实保留，由服务端报「未知类型」。
  assert.deepEqual(parseFieldSpec('doc:blob'), { fields: ['doc'], types: { doc: 'blob' } });
  assert.deepEqual(parseFieldSpec(''), { fields: [], types: {} });
});

test('输出字段可带类型注解且改名后清理旧类型', () => {
  const doc = definition();
  const typed = setOutputFields(doc, 'main', 'mod-build', 'result', ['report', 'logs'], { report: 'document' });
  assert.deepEqual(typed.nodes[1].outputs[0].field_types, { report: 'document' });
  // 字段改名后，旧字段的类型注解不再保留。
  const renamed = setOutputFields(typed, 'main', 'mod-build', 'result', ['report_v2'], {});
  assert.deepEqual(renamed.nodes[1].outputs[0].field_types, undefined);
  assert.deepEqual(renamed.nodes[1].outputs[0].fields, ['report_v2']);
});

test('数据绑定可在主画布与模块内分别新增和删除', () => {
  const doc = definition();
  const extra = {
    binding_id: 'b-new',
    source: { kind: 'node_output', node_id: 'start', field: 'brief' },
    target: { node_id: 'end', field: 'summary' },
  };
  const added = addDataBinding(doc, 'main', extra);
  assert.equal(added.data_bindings.length, 2);
  assert.equal(doc.data_bindings.length, 1);
  // 模块内的绑定不串到主画布。
  const moduleBinding = {
    binding_id: 'b-mod', source: { kind: 'constant', value: 'v' }, target: { node_id: 'B01', field: 'note' },
  };
  const inModule = addDataBinding(added, 'mod-build', moduleBinding);
  assert.equal(inModule.data_bindings.length, 2);
  assert.equal(inModule.modules[0].data_bindings.length, 2);
  const removed = removeDataBinding(inModule, 'mod-build', 'b-mod');
  assert.equal(removed.modules[0].data_bindings.length, 1);
  // 重复 binding_id 不覆盖已有绑定。
  assert.equal(addDataBinding(doc, 'main', { ...extra, binding_id: 'b-1' }), doc);
});

test('资源绑定可挂载、删除并按作用域编号', () => {
  const doc = definition();
  const added = addResourceBinding(doc, 'main', {
    binding_id: 'r-1', node_id: 'mod-build', kind: 'tool', ref: 'fs',
  });
  assert.equal(added.resource_bindings.length, 1);
  assert.equal(nextBindingId(added, 'main', 'r'), 'r-2');
  // 同一作用域内重复 ID 不重复添加。
  assert.equal(addResourceBinding(added, 'main', {
    binding_id: 'r-1', node_id: 'mod-build', kind: 'tool', ref: 'fs',
  }), added);
  const removed = removeResourceBinding(added, 'main', 'r-1');
  assert.deepEqual(removed.resource_bindings, []);
  assert.equal(bindingsOf(doc, 'main').resource.length, 0);
});

test('能力挂载类型与配置引用可推断', () => {
  assert.deepEqual(resourceKindsFor('llm'), ['model']);
  assert.deepEqual(resourceKindsFor('agent'), ['agent', 'model', 'tool']);
  assert.deepEqual(resourceKindsFor('task'), ['tool']);
  assert.deepEqual(resourceKindsFor('multi_agent'), ['agent']);
  assert.deepEqual(resourceKindsFor('knowledge_retrieval'), ['knowledge']);
  assert.deepEqual(resourceKindsFor('condition'), []);

  const llm = {
    node_id: 'llm-1', type: 'llm', name: 'LLM',
    config: { model_ref: 'deepseek-chat', prompt_template: '总结' },
    inputs: [{ port: 'in' }], outputs: [{ port: 'text' }],
  };
  const withLlm = addNode(definition(), 'main', llm);
  assert.deepEqual(configResourceRefs(llm), [{ kind: 'model', ref: 'deepseek-chat' }]);
  const wired = inferResourceBindings(withLlm, 'main', 'llm-1');
  assert.deepEqual(wired.resource_bindings, [{
    binding_id: 'r-1', node_id: 'llm-1', kind: 'model', ref: 'deepseek-chat',
  }]);
  // 已有同 kind/ref 绑定时不重复补。
  assert.equal(inferResourceBindings(wired, 'main', 'llm-1'), wired);

  const multi = {
    node_id: 'ma-1', type: 'multi_agent', name: '多 Agent',
    config: { instruction: '协同', agent_refs: ['planner', 'coder'], coordinator_ref: 'planner' },
    inputs: [{ port: 'in' }], outputs: [{ port: 'result' }],
  };
  assert.deepEqual(configResourceRefs(multi), [
    { kind: 'agent', ref: 'planner' },
    { kind: 'agent', ref: 'coder' },
  ]);
  const retrieval = {
    node_id: 'kr-1', type: 'knowledge_retrieval', name: '知识检索',
    config: { knowledge_ref: 'team-wiki', query_template: '规范 {{topic}}' },
    inputs: [{ port: 'in' }], outputs: [{ port: 'data' }],
  };
  assert.deepEqual(configResourceRefs(retrieval), [{ kind: 'knowledge', ref: 'team-wiki' }]);
});

test('字段锁持久化在节点上并可清空', () => {
  const doc = definition();
  const locked = setNodeLockedFields(doc, 'main', 'mod-build', ['name', 'config', 'name']);
  assert.deepEqual(lockedFieldsOf(locked.nodes[1]), ['name', 'config']);
  // 原定义不受影响。
  assert.deepEqual(lockedFieldsOf(doc.nodes[1]), []);
  const cleared = setNodeLockedFields(locked, 'main', 'mod-build', []);
  assert.deepEqual(lockedFieldsOf(cleared.nodes[1]), []);
  assert.equal('locked_fields' in cleared.nodes[1], false);
  // 模块内节点同样支持。
  const inModule = setNodeLockedFields(doc, 'mod-build', 'B01', ['config.description']);
  assert.deepEqual(lockedFieldsOf(inModule.modules[0].nodes[1]), ['config.description']);
});

test('补丁操作有可读的逐条说明', () => {
  assert.equal(describePatchOperation({
    op: 'rename_node', scope: 'main', node_id: 'T01', name: '新名字',
  }), '主画布 · T01 改名→新名字');
  assert.equal(describePatchOperation({
    op: 'connect', scope: 'module:mod-build',
    edge: { source_node_id: 'A', source_port: 'result', target_node_id: 'B', target_port: 'in' },
  }), '模块 mod-build · 连线 A.result → B.in');
  assert.equal(describePatchOperation({
    op: 'remove_node', scope: 'main', node_id: 'T02', edges: [], bindings: ['b-1'],
  }), '主画布 · 删除 T02（连带边 0 条、绑定 1 条）');
});
