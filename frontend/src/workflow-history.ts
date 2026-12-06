import type { WorkflowDefinition } from './api/generated/contracts';
import type { Point } from './workflow';

/**
 * 画布编辑历史（P7）：纯函数历史栈，覆盖增删节点/连线、改名、配置与锁定。
 *
 * 快照同时记录 `definition` 与 `positions`：
 * - `definition` 是业务内容，撤销后由用户手动保存；
 * - `positions` 是布局，画布拖动即写服务端布局接口，撤销时要一并还原。
 *
 * 约定：
 * - 历史里存的是「每次编辑之前」的状态，撤销时回到过去，重做时回到未来；
 * - 连续编辑同一处（如逐字输入配置）在时间窗内合并为一步，避免撤销一格一格退；
 * - 撤销/重做后清空合并键，防止新编辑与旧条目合并。
 */

export type WorkflowSnapshot = {
  definition: WorkflowDefinition;
  positions: Record<string, Point>;
};

export type HistoryState = {
  past: WorkflowSnapshot[];
  future: WorkflowSnapshot[];
  /** 最近一次合并键：相同键的连续编辑合并为一步。 */
  lastKey: string | null;
  /** 最近一次编辑的时间戳（毫秒），用于判断是否落在合并窗口内。 */
  lastAt: number;
};

/** 历史上限：超出后丢弃最旧的一条，避免长时间编辑把内存撑满。 */
export const HISTORY_LIMIT = 50;

/** 合并窗口：同键编辑间隔小于该值视为同一次连续编辑。 */
export const COALESCE_WINDOW_MS = 800;

export function emptyHistory(): HistoryState {
  return { past: [], future: [], lastKey: null, lastAt: 0 };
}

/**
 * 记录一次编辑：`current` 是编辑发生前的状态。
 * `coalesceKey` 相同的连续编辑只保留最早的前置状态，撤销时一步回到那次编辑之前。
 */
export function recordEdit(
  history: HistoryState, current: WorkflowSnapshot,
  coalesceKey?: string, now: number = Date.now(),
): HistoryState {
  if (coalesceKey && history.lastKey === coalesceKey && now - history.lastAt < COALESCE_WINDOW_MS) {
    return { ...history, lastAt: now };
  }
  const past = [...history.past, current];
  if (past.length > HISTORY_LIMIT) past.splice(0, past.length - HISTORY_LIMIT);
  return { past, future: [], lastKey: coalesceKey ?? null, lastAt: now };
}

/** 撤销：把当前状态挪进 future，并返回要恢复的快照；没有历史时返回 null。 */
export function undoEdit(
  history: HistoryState, current: WorkflowSnapshot,
): { history: HistoryState; snapshot: WorkflowSnapshot | null } {
  if (!history.past.length) return { history, snapshot: null };
  const snapshot = history.past[history.past.length - 1];
  return {
    history: {
      past: history.past.slice(0, -1),
      future: [current, ...history.future].slice(0, HISTORY_LIMIT),
      lastKey: null,
      lastAt: 0,
    },
    snapshot,
  };
}

/** 重做：把当前状态挪回 past，并返回要恢复的快照；没有未来时返回 null。 */
export function redoEdit(
  history: HistoryState, current: WorkflowSnapshot,
): { history: HistoryState; snapshot: WorkflowSnapshot | null } {
  if (!history.future.length) return { history, snapshot: null };
  const snapshot = history.future[0];
  return {
    history: {
      past: [...history.past, current].slice(-HISTORY_LIMIT),
      future: history.future.slice(1),
      lastKey: null,
      lastAt: 0,
    },
    snapshot,
  };
}
