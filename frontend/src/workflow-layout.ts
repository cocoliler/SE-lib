import type { Point } from './workflow';

/**
 * 画布布局的纯函数层。
 *
 * 坐标记录以 `scopeId:nodeId` 为键（主画布用 `main:` 前缀），
 * 与工作流定义分开保存：改坐标不动定义，改定义不动坐标。
 * 这里只做计算，不发请求，面板拿到结果后统一写回布局接口。
 */

/** 坐标记录的键：作用域 + 节点 ID。 */
export function layoutKey(scopeId: string, nodeId: string): string {
  return scopeId + ':' + nodeId;
}

/** 服务端返回的扁平键属于主画布，补上前缀后与本地键一致。 */
export function normalizePositions(raw: Record<string, Point>): Record<string, Point> {
  const result: Record<string, Point> = {};
  for (const [key, point] of Object.entries(raw)) {
    result[key.includes(':') ? key : 'main:' + key] = point;
  }
  return result;
}

/** 取出某个作用域的坐标，键退化成节点 ID。 */
export function scopePositionsOf(positions: Record<string, Point>, scopeId: string): Record<string, Point> {
  const prefix = scopeId + ':';
  const result: Record<string, Point> = {};
  for (const [key, point] of Object.entries(positions)) {
    if (key.startsWith(prefix)) result[key.slice(prefix.length)] = point;
  }
  return result;
}

/** 节点卡片的大致尺寸，批量排布时用作步长。 */
const NODE_WIDTH = 240;
const NODE_HEIGHT = 160;

/** 批量对齐模式：贴左、贴顶、横排、竖排。 */
export type AlignMode = 'left' | 'top' | 'row' | 'column';

/**
 * 视觉分组：把若干节点圈在一起，纯画布视图。
 *
 * 分组不进工作流定义（契约里没有这个概念），只保存在浏览器本地，
 * 用来做「分组和子工作流视觉组织」；子工作流本身仍由模块节点承担。
 */
export type WorkflowGroup = { id: string; title: string; scopeId: string; nodeIds: string[] };

/** 分组包围盒。 */
export type GroupFrame = { id: string; title: string; x: number; y: number; width: number; height: number };

/** 节点尺寸估算：分组框按它留出边距，真实尺寸由画布测量。 */
const NODE_ESTIMATE = { width: 220, height: 120 };

/** 分组框相对成员节点的留白。 */
const FRAME_PADDING = { left: 24, top: 44, right: 24, bottom: 24 };

/**
 * 按成员节点的当前坐标算出分组包围盒。
 *
 * 坐标取画布上的实时位置，因此拖动成员时分组框会跟着移动；
 * 成员为空的分组不产出框（成员被删掉后分组自动失效）。
 */
export function groupFramesOf(
  groups: WorkflowGroup[],
  nodes: { id: string; position: Point }[],
  size: { width: number; height: number } = NODE_ESTIMATE,
): GroupFrame[] {
  const frames: GroupFrame[] = [];
  for (const group of groups) {
    const members = nodes.filter((node) => group.nodeIds.includes(node.id));
    if (!members.length) continue;
    const minX = Math.min(...members.map((node) => node.position.x));
    const minY = Math.min(...members.map((node) => node.position.y));
    const maxX = Math.max(...members.map((node) => node.position.x + size.width));
    const maxY = Math.max(...members.map((node) => node.position.y + size.height));
    frames.push({
      id: group.id,
      title: group.title,
      x: minX - FRAME_PADDING.left,
      y: minY - FRAME_PADDING.top,
      width: maxX - minX + FRAME_PADDING.left + FRAME_PADDING.right,
      height: maxY - minY + FRAME_PADDING.top + FRAME_PADDING.bottom,
    });
  }
  return frames;
}

/**
 * 批量对齐选中节点的坐标。
 *
 * 只动选中集合里的节点，其余坐标原样保留；
 * 选中不足两个（或没有已保存坐标）时原样返回，
 * 调用方据此判断「这次排布没有产生变化」。
 */
export function alignNodePositions(
  positions: Record<string, Point>, scopeId: string, ids: string[], mode: AlignMode, gap = 40,
): Record<string, Point> {
  const picked = ids
    .map((id) => ({ id, point: positions[layoutKey(scopeId, id)] }))
    .filter((item): item is { id: string; point: Point } => Boolean(item.point));
  if (picked.length < 2) return positions;
  const next = { ...positions };
  if (mode === 'left') {
    const x = Math.min(...picked.map((item) => item.point.x));
    for (const item of picked) next[layoutKey(scopeId, item.id)] = { x, y: item.point.y };
    return next;
  }
  if (mode === 'top') {
    const y = Math.min(...picked.map((item) => item.point.y));
    for (const item of picked) next[layoutKey(scopeId, item.id)] = { x: item.point.x, y };
    return next;
  }
  if (mode === 'row') {
    // 先按现有纵坐标分行，同行内按横坐标从左到右。
    const sorted = [...picked].sort((a, b) => a.point.y - b.point.y || a.point.x - b.point.x);
    const y = sorted[0].point.y;
    let x = sorted[0].point.x;
    for (const item of sorted) {
      next[layoutKey(scopeId, item.id)] = { x, y };
      x += NODE_WIDTH + gap;
    }
    return next;
  }
  const sorted = [...picked].sort((a, b) => a.point.x - b.point.x || a.point.y - b.point.y);
  const x = sorted[0].point.x;
  let y = sorted[0].point.y;
  for (const item of sorted) {
    next[layoutKey(scopeId, item.id)] = { x, y };
    y += NODE_HEIGHT + gap;
  }
  return next;
}
