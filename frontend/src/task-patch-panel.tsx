import { useState } from 'react';
import type {
  ApplyTaskPatchRequest, PlanRevision, PlanningMode, TaskPatch, TaskPatchPreview, TaskPatchPreviewRequest,
} from './api/generated/contracts';

export function patchAssumptions(base: Pick<PlanRevision, 'tasks' | 'confirmed_assumption_ids'>, patch: TaskPatch) {
  const original = new Map(base.tasks.map((task) => [task.task_id, task]));
  const merged = new Map(original);
  for (const operation of patch.operations) merged.set(operation.task.task_id, operation.task);
  const prior = new Set(base.confirmed_assumption_ids);
  const assumptions = [...merged].flatMap(([taskId, task]) => task.assumptions.map((item) => {
    const unchanged = original.get(taskId)?.assumptions.some(
      (previous) => previous.id === item.id && previous.text === item.text && previous.impact === item.impact,
    );
    return { ...item, previouslyConfirmed: item.impact === 'low' && prior.has(item.id) && !!unchanged };
  }));
  return {
    low: assumptions.filter((item) => item.impact === 'low'),
    critical: assumptions.filter((item) => item.impact === 'critical'),
  };
}

export function TaskPatchPanel({ revision, previewPatch, applyPatch, act }: {
  revision: PlanRevision;
  previewPatch(data: TaskPatchPreviewRequest): Promise<TaskPatchPreview>;
  applyPatch(data: ApplyTaskPatchRequest): Promise<void>;
  act(operation: () => Promise<void>): Promise<boolean>;
}) {
  const [target, setTarget] = useState('');
  const [instructions, setInstructions] = useState('');
  const [mode, setMode] = useState<PlanningMode>('TEST');
  const [preview, setPreview] = useState<TaskPatchPreview | null>(null);
  const [confirmed, setConfirmed] = useState<string[]>([]);
  const [name, setName] = useState('');
  const assumptions = preview && patchAssumptions(revision, preview.patch);
  const canApply = assumptions && assumptions.critical.length === 0 && preview?.validation_report.valid
    && assumptions.low.every((item) => confirmed.includes(item.id));
  const selected = revision.tasks.find((task) => task.task_id === target);

  async function generate() {
    await act(async () => {
      setPreview(null);
      setConfirmed([]);
      const result = await previewPatch({
        base_hash: revision.hash, target_task_id: target, instructions: instructions.trim(), mode,
      });
      setPreview(result);
      setConfirmed(patchAssumptions(revision, result.patch).low
        .filter((item) => item.previouslyConfirmed).map((item) => item.id));
    });
  }

  return <details className="backend-section">
    <summary>局部细化 · v{revision.revision}</summary>
    <label>选择任务<select value={target} onChange={(event) => {
      setTarget(event.target.value);
      setPreview(null);
    }}>
      <option value="" disabled>选择已保存的任务</option>
      {revision.tasks.map((task) => <option key={task.task_id} value={task.task_id}>{task.name} · {task.task_id}</option>)}
    </select></label>
    <label>细化要求<textarea maxLength={2000} value={instructions}
      placeholder="例如，把验收条件细化为输入、操作和期望结果"
      onChange={(event) => { setInstructions(event.target.value); setPreview(null); }} /></label>
    <label>细化模式<select value={mode} onChange={(event) => {
      setMode(event.target.value as PlanningMode);
      setPreview(null);
    }}>
      <option value="TEST">离线测试</option><option value="REAL">真实模型</option>
    </select></label>
    <div className="actions">
      <button disabled={!target || !instructions.trim()} onClick={() => void generate()}>生成补丁预览</button>
    </div>
    {preview && <div className="backend-patch-result">
      <p role="status">{preview.validation_report.valid ? '整图校验通过' : '整图校验未通过'}
        {preview.usage?.total_tokens != null ? ' · ' + preview.usage.total_tokens + ' token' : ''}</p>
      <p>{preview.patch.reason}</p>
      <p className="muted">影响任务 {preview.affected_task_ids.join('、')}</p>
      {preview.validation_report.errors.map((issue, index) => <p key={index} className="error">{issue.path} {issue.message}</p>)}
      {preview.validation_report.warnings.map((issue, index) => <p key={index}>{issue.path} {issue.message}</p>)}
      {selected && <details>
        <summary>原任务 · {selected.name}</summary>
        <p>{selected.description}</p>
        <ul>{selected.acceptance_criteria.map((criterion, index) => <li key={index}>{criterion}</li>)}</ul>
      </details>}
      {preview.patch.operations.map(({ op, task }) => <details key={task.task_id}>
        <summary>{op === 'add' ? '新增' : '更新'} {task.name} · {task.task_id}</summary>
        <p>{task.description}</p>
        {task.dependencies.length > 0 && <p>依赖 {task.dependencies.join('、')}</p>}
        <ul>{task.acceptance_criteria.map((criterion, number) => <li key={number}>{criterion}</li>)}</ul>
      </details>)}
      {assumptions?.critical.map((item) => <p className="error" key={item.id}>待补规格 · {item.text}</p>)}
      {assumptions?.low.map((item) => <label className="backend-assumption" key={item.id}>
        <input type="checkbox" checked={confirmed.includes(item.id)} onChange={(event) =>
          setConfirmed((ids) => event.target.checked ? [...ids, item.id] : ids.filter((id) => id !== item.id))} />
        <span>{item.text}</span>
      </label>)}
      <label>新版本名称（可选）<input maxLength={80} value={name} onChange={(event) => setName(event.target.value)} /></label>
      <div className="actions"><button className="primary" disabled={!canApply} onClick={() => {
        void act(() => applyPatch({
          patch: preview.patch, name: name.trim() || null, confirmed_assumption_ids: confirmed,
        }));
      }}>应用补丁并保存新版本</button></div>
    </div>}
  </details>;
}
