import assert from 'node:assert/strict';
import { test } from 'node:test';
import { build } from 'esbuild';

async function load(path) {
  const result = await build({ entryPoints: [path], bundle: true, platform: 'node', format: 'esm', write: false });
  return import('data:text/javascript;base64,' + Buffer.from(result.outputFiles[0].contents).toString('base64'));
}

const {
  layoutKey, normalizePositions, scopePositionsOf, alignNodePositions, groupFramesOf,
} = await load('src/workflow-layout.ts');

function positions() {
  return {
    'main:a': { x: 0, y: 0 },
    'main:b': { x: 300, y: 200 },
    'main:c': { x: 600, y: 40 },
    'mod-build:x': { x: 10, y: 20 },
  };
}

test('布局键按作用域加前缀，扁平键归属主画布', () => {
  assert.equal(layoutKey('main', 'a'), 'main:a');
  assert.equal(layoutKey('mod-build', 'x'), 'mod-build:x');
  const normalized = normalizePositions({ a: { x: 1, y: 2 }, 'mod-build:x': { x: 3, y: 4 } });
  assert.deepEqual(normalized, {
    'main:a': { x: 1, y: 2 },
    'mod-build:x': { x: 3, y: 4 },
  });
});

test('作用域坐标只取本作用域且键退化成节点 ID', () => {
  const scoped = scopePositionsOf(positions(), 'main');
  assert.deepEqual(Object.keys(scoped).sort(), ['a', 'b', 'c']);
  assert.deepEqual(scoped.c, { x: 600, y: 40 });
  const module = scopePositionsOf(positions(), 'mod-build');
  assert.deepEqual(module, { x: { x: 10, y: 20 } });
});

test('左对齐把所有选中节点贴到最左坐标，不动未选中的节点', () => {
  const next = alignNodePositions(positions(), 'main', ['a', 'b', 'c'], 'left');
  assert.equal(next['main:a'].x, 0);
  assert.equal(next['main:b'].x, 0);
  assert.equal(next['main:c'].x, 0);
  // 纵坐标保持原样。
  assert.equal(next['main:b'].y, 200);
  // 未选中的节点坐标不变。
  assert.deepEqual(next['mod-build:x'], { x: 10, y: 20 });
  // 原记录不被修改。
  assert.equal(positions()['main:b'].x, 300);
});

test('顶对齐把所有选中节点贴到最上坐标', () => {
  const next = alignNodePositions(positions(), 'main', ['a', 'b', 'c'], 'top');
  assert.equal(next['main:a'].y, 0);
  assert.equal(next['main:b'].y, 0);
  assert.equal(next['main:c'].y, 0);
  assert.equal(next['main:c'].x, 600);
});

test('横向排列按现有纵坐标分行并依次排开', () => {
  const next = alignNodePositions(positions(), 'main', ['a', 'b', 'c'], 'row');
  // 纵坐标最小的是 a（y=0），整行贴到它所在的高度。
  assert.equal(next['main:a'].y, 0);
  assert.equal(next['main:b'].y, 0);
  assert.equal(next['main:c'].y, 0);
  // 行内按横坐标从左到右依次排开。
  assert.equal(next['main:a'].x, 0);
  assert.ok(next['main:a'].x < next['main:c'].x);
  assert.ok(next['main:c'].x < next['main:b'].x);
});

test('纵向排列按现有横坐标排序并依次排开', () => {
  const next = alignNodePositions(positions(), 'main', ['a', 'b', 'c'], 'column');
  assert.equal(next['main:a'].x, 0);
  assert.ok(next['main:a'].y < next['main:b'].y);
  assert.ok(next['main:b'].y < next['main:c'].y);
  assert.equal(next['main:a'].x, next['main:c'].x);
});

test('选中不足两个或没有保存过坐标时原样返回', () => {
  const source = positions();
  assert.equal(alignNodePositions(source, 'main', ['a'], 'left'), source);
  assert.equal(alignNodePositions(source, 'main', [], 'row'), source);
  // 选中的节点没有坐标记录时也算不了排布。
  assert.equal(alignNodePositions(source, 'main', ['a', 'zz'], 'left'), source);
});

test('不同作用域的坐标互不干扰', () => {
  const source = {
    'main:a': { x: 0, y: 0 },
    'mod-build:x': { x: 10, y: 20 },
    'mod-build:y': { x: 90, y: 20 },
  };
  const next = alignNodePositions(source, 'mod-build', ['x', 'y'], 'left');
  assert.equal(next['mod-build:x'].x, 10);
  assert.equal(next['mod-build:y'].x, 10);
  // 主画布的坐标不受模块作用域排布影响。
  assert.deepEqual(next['main:a'], { x: 0, y: 0 });
});

test('分组外框按成员节点坐标算出并留出标题位置', () => {
  const groups = [{ id: 'g1', title: '分组 1', scopeId: 'main', nodeIds: ['a', 'b'] }];
  const nodes = [
    { id: 'a', position: { x: 0, y: 0 } },
    { id: 'b', position: { x: 300, y: 200 } },
    { id: 'c', position: { x: 900, y: 900 } },
  ];
  const frames = groupFramesOf(groups, nodes, { width: 220, height: 120 });

  assert.equal(frames.length, 1);
  const frame = frames[0];
  assert.equal(frame.title, '分组 1');
  // 左边留 24、上边留 44 给标题。
  assert.equal(frame.x, -24);
  assert.equal(frame.y, -44);
  // 右边界按最右成员加节点宽度，再留 24。
  assert.equal(frame.width, 300 + 220 + 24 + 24);
  assert.equal(frame.height, 200 + 120 + 44 + 24);
});

test('成员为空的分组不产出外框', () => {
  const groups = [{ id: 'g1', title: '空组', scopeId: 'main', nodeIds: ['gone'] }];
  assert.deepEqual(groupFramesOf(groups, [{ id: 'a', position: { x: 0, y: 0 } }]), []);
});
