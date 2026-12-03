import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ApiFailure, backendApi } from './api/client';
import type {
  Granularity, Layout as RemoteLayout, ModuleContract, PlanDerivation, PlanRevision, PlanRevisionSummary,
  PlanningMode, PlanningPolicy, PlanningRun, PlanningScope, Project as RemoteProject, RefineDiff, SavePlanRequest,
  SpecRevision, Task, TaskProposal,
} from './api/generated/contracts';
import { decodeLayout, encodeLayout, type Layout } from './layout';
import {
  allRefineSelection, applyRefineDiff, assessModules, assignTaskModule, normalizeContractText,
  normalizeModules, validateSpec, type RefineSelection,
} from './plan';
import { emptyLayout, type Project, type Workspace } from './storage';

type Binding = {
  projectId: string;
  planId?: string;
  origin?: { id: string; specId: string; policy: PlanningPolicy | null };
};
const statusLabels = {
  QUEUED: '排队中', RUNNING: '规划中', SUCCEEDED: '规划完成', NEEDS_INPUT: '需要补充信息', FAILED: '规划失败',
};
const fixtureDefaults: Record<'FULL' | 'OUTLINE', string> = { FULL: 'diamond', OUTLINE: 'modules-basic' };
const complexityLabels = { S: '小', M: '中', L: '大' } as const;

function readBinding(key: string): Binding | null {
  try { return JSON.parse(localStorage.getItem(key) ?? 'null'); }
  catch { return null; }
}

export function BackendPanel({ project, update, publish, viewingVersion, onViewVersion, focusModule, onFocusModule }: {
  project: Project;
  update(apply: (workspace: Workspace) => Workspace): void;
  publish(value: { workspace: Workspace; result: PlanDerivation } | null): void;
  viewingVersion: boolean;
  onViewVersion(view: { revision: PlanRevision; layout: Layout | null } | null): void;
  focusModule: string | null;
  onFocusModule(module: string | null): void;
}) {
  const workspace = project.workspace;
  const latest = useRef(workspace);
  latest.current = workspace;
  const storageKey = 'flowstudio.backend.v1.' + project.id;
  const [binding, setBinding] = useState(() => readBinding(storageKey));
  const [controller] = useState(() => new AbortController());
  const [api] = useState(() => backendApi(controller.signal));
  const [spec, setSpec] = useState<SpecRevision | null>(null);
  const [head, setHead] = useState<PlanRevisionSummary | null>(null);
  const [history, setHistory] = useState<PlanRevisionSummary[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [viewed, setViewed] = useState<PlanRevision | null>(null);
  const [serverLayout, setServerLayout] = useState<RemoteLayout | null>(null);
  const [remoteProjects, setRemoteProjects] = useState<RemoteProject[] | null>(null);
  const [remoteCursor, setRemoteCursor] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const locked = useRef(false);
  const [message, setMessage] = useState('');
  const [failure, setFailure] = useState('');
  const pendingKey = storageKey + '.pending';
  const [pending, setPending] = useState<string | null>(() => {
    try { return sessionStorage.getItem(pendingKey); }
    catch { return null; }
  });
  const [run, setRun] = useState<PlanningRun | null>(null);
  const [now, setNow] = useState(Date.now);
  const [candidate, setCandidate] = useState<{
    specId: string; proposal: TaskProposal; modules?: ModuleContract[];
  } | null>(null);
  // 细化结果等待逐项采纳；base 保留引用用于检测草稿在等待期间是否被改动。
  const [refine, setRefine] = useState<{
    runId: string; moduleId: string | null; taskId: string | null;
    basePlan: Workspace['plan']; baseModules: ModuleContract[] | undefined;
    mergedTasks: Task[]; modules: ModuleContract[]; diff: RefineDiff;
    selection: RefineSelection;
  } | null>(null);
  const [mode, setMode] = useState<PlanningMode>('REAL');
  const [scope, setScope] = useState<PlanningScope>('OUTLINE');
  const [fixture, setFixture] = useState(fixtureDefaults.OUTLINE);
  const [granularity, setGranularity] = useState<Granularity>('standard');
  const [constraints, setConstraints] = useState('');
  const [policyText, setPolicyText] = useState('');
  const [confirmed, setConfirmed] = useState<{ tasks: Workspace['plan']['tasks']; ids: string[] } | null>(null);
  const [orchestratedPlan, setOrchestratedPlan] = useState<Workspace['plan'] | null>(null);
  // null 表示弹窗关闭；字符串是正在编辑的版本名称。
  const [naming, setNaming] = useState<string | null>(null);
  const nameInput = useRef<HTMLInputElement>(null);
  const namingOpen = naming !== null;

  useEffect(() => () => controller.abort(), [controller]);
  useEffect(() => {
    if (namingOpen && document.activeElement !== nameInput.current) nameInput.current?.focus();
  }, [namingOpen]);
  useEffect(() => {
    if (!pending) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [pending]);

  function track(id: string | null) {
    setPending(id);
    try {
      if (id) sessionStorage.setItem(pendingKey, id);
      else sessionStorage.removeItem(pendingKey);
    } catch { /* Keep tracking in this page when session storage is unavailable. */ }
  }

  function remember(value: Binding) {
    setBinding(value);
    try { localStorage.setItem(storageKey, JSON.stringify(value)); }
    catch { throw new Error('服务端操作已完成，但浏览器无法保存项目关联。'); }
  }

  async function act(operation: () => Promise<void>): Promise<boolean> {
    if (locked.current) return false;
    locked.current = true;
    setBusy(true);
    setFailure('');
    setMessage('');
    let ok = true;
    try { await operation(); }
    catch (error) {
      ok = false;
      if (controller.signal.aborted) return false;
      if (error instanceof ApiFailure) {
        const { code, issues, request_id } = error.detail;
        const hint = code === 'REVISION_CONFLICT' ? '请比较服务端版本和本地草稿，再刷新版本信息。' : '';
        setFailure([error.message, ...issues.map((issue) => issue.path + ' ' + issue.message),
          hint, code + ' · 请求 ' + request_id].filter(Boolean).join('\n'));
      } else {
        setFailure(error instanceof TypeError ? '无法连接后端，请检查服务是否已启动。' :
          error instanceof Error ? error.message : '后端操作失败');
      }
    } finally {
      locked.current = false;
      if (!controller.signal.aborted) setBusy(false);
    }
    return ok;
  }

  async function refresh(target: Binding) {
    setReady(false);
    const [specs, revisions] = await Promise.all([
      api.specs(target.projectId),
      target.planId ? api.history(target.planId) : null,
    ]);
    const nextHead = revisions?.items[0] ?? null;
    setSpec(specs.items[0] ?? null);
    setHead(nextHead);
    setHistory(revisions?.items ?? []);
    setCursor(revisions?.next_cursor ?? null);
    setViewed(null);
    setServerLayout(null);
    onViewVersion(null);
    publish(null);
    setReady(true);
  }

  const content = workspace.spec && normalizeContractText(workspace.spec);
  const specMatches = !!spec && !!content && equal(spec.content, content);
  const validSpec = !!content && !validateSpec(content).length;
  const origin = specMatches && binding?.origin?.specId === spec?.id && workspace.planningRunId === binding?.origin?.id ? binding?.origin : undefined;
  const lowAssumptions = workspace.plan.tasks.flatMap((task) => task.assumptions.filter((item) => item.impact === 'low'));
  const criticalAssumptions = workspace.plan.tasks.flatMap((task) => task.assumptions.filter((item) => item.impact === 'critical'));
  const confirmedIds = confirmed?.tasks === workspace.plan.tasks ? confirmed.ids : [];
  const pendingIds = lowAssumptions.filter((item) => !confirmedIds.includes(item.id));
  const modules = normalizeModules(workspace.modules);
  const moduleCheck = assessModules(modules, normalizeContractText(workspace.plan).tasks);
  const planReady = ready && specMatches && workspace.plan.tasks.length > 0
    && !workspace.plan.blocking_questions.length && !moduleCheck.issues.length;
  /** 保存的唯一门槛：先回到当前草稿，再处理假设与模块；null 表示可以保存。 */
  const saveBlocker = viewingVersion ? '正在查看服务端版本，需先回到当前草稿'
    : criticalAssumptions.length ? '存在关键假设，需补充规格'
      : pendingIds.length ? '待确认假设 ' + (lowAssumptions.length - pendingIds.length) + ' / ' + lowAssumptions.length
        : moduleCheck.issues.length ? '模块与任务不一致，需先处理'
          : !planReady ? '需先补全任务' : null;
  const canSave = saveBlocker === null;
  const running = !!pending || run?.status === 'QUEUED' || run?.status === 'RUNNING';
  const activeStep = !binding ? 0
    : !specMatches ? 1
      : candidate ? 3
        : running || workspace.plan.tasks.length === 0 ? 2
          : orchestratedPlan !== workspace.plan ? 4 : 5;
  const stepState = (step: number) => step < activeStep ? 'done' : step === activeStep ? 'current' : 'idle';
  const granularityLabel = granularity === 'coarse' ? '粗略' : granularity === 'fine' ? '细致' : '标准';
  const constraintCount = constraints.split('\n').map((line) => line.trim()).filter(Boolean).length;
  const scopeLabel = scope === 'OUTLINE' ? '模块草案' : '完整任务';
  const optionsSummary = scopeLabel + (scope === 'FULL' ? ' · ' + granularityLabel : '')
    + ' · ' + (constraintCount ? constraintCount + ' 条约束' : '无额外约束')
    + (policyText.trim() ? ' · 自定义策略' : '');

  function policy(): PlanningPolicy | null {
    if (!policyText.trim()) return null;
    try { return JSON.parse(policyText) as PlanningPolicy | null; }
    catch { throw new Error('规划策略须为有效的 JSON。'); }
  }

  async function saveSpec() {
    if (!binding || !content || !validSpec) return;
    if (specMatches) { setMessage('当前规格已保存到服务端。'); return; }
    setSpec(await api.saveSpec(binding.projectId, { expected_revision: spec?.revision ?? 0, content }));
    setCandidate(null);
    setRun(null);
    setOrchestratedPlan(null);
    publish(null);
    setMessage('规格版本已保存。');
  }

  async function generate() {
    if (!spec || !specMatches) return;
    setCandidate(null);
    setRun(null);
    setOrchestratedPlan(null);
    const created = await api.startRun({
      spec_revision_id: spec.id, mode, scope, ...(mode === 'TEST' ? { fixture_id: fixture.trim() } : {}),
      config: { model: 'configured-default', granularity,
        planning_constraints: constraints.split('\n').map((line) => line.trim()).filter(Boolean), policy: policy() },
    });
    track(created.id);
    await followRun(created.id);
  }

  async function waitForRun(id: string): Promise<PlanningRun> {
    const readStatus = async () => {
      try { return await api.run(id); }
      catch (error) {
        if (error instanceof ApiFailure && error.detail.code === 'NOT_FOUND') track(null);
        throw error;
      }
    };
    let next = await readStatus();
    while (next.status === 'QUEUED' || next.status === 'RUNNING') {
      setNow(Date.now());
      setRun(next);
      await new Promise<void>((resolve) => window.setTimeout(resolve, 1500));
      next = await readStatus();
    }
    setRun(next);
    track(null);
    return next;
  }

  async function followRun(id: string) {
    const next = await waitForRun(id);
    if (next.status === 'SUCCEEDED') {
      const { tasks } = await api.tasks(next.id);
      setCandidate({
        specId: next.spec_revision_id,
        proposal: { schema_version: '1.0', tasks, blocking_questions: [] },
        modules: next.modules ?? undefined,
      });
    }
  }

  function runConfig() {
    return {
      model: 'configured-default', granularity,
      planning_constraints: constraints.split('\n').map((line) => line.trim()).filter(Boolean),
      policy: policy(),
    };
  }

  /** MODULE_REFINE 与 TASK_REFINE 共用同一条提交/合并路径，仅目标不同。 */
  async function startRefine(target: { moduleId?: string; taskId?: string }) {
    if (!spec || !specMatches || !modules) return;
    setRefine(null);
    setCandidate(null);
    const created = await api.startRun({
      spec_revision_id: spec.id, mode,
      scope: target.moduleId ? 'MODULE_REFINE' : 'TASK_REFINE',
      ...(mode === 'TEST' ? { fixture_id: fixture.trim() } : {}),
      ...(target.moduleId ? { module_id: target.moduleId } : { task_id: target.taskId }),
      base_modules: normalizeModules(workspace.modules),
      base_tasks: normalizeContractText(workspace.plan).tasks,
      locked_task_ids: workspace.lockedTaskIds ?? [],
      config: runConfig(),
    });
    track(created.id);
    const next = await waitForRun(created.id);
    if (next.status !== 'SUCCEEDED' || !next.proposal || !next.modules || !next.refine) {
      setMessage('细化未完成：' + statusLabels[next.status]
        + (next.error ? ' · ' + next.error.message : ''));
      return;
    }
    const diff = next.refine.diff;
    setRefine({
      runId: next.id, moduleId: next.module_id ?? null, taskId: next.task_id ?? null,
      basePlan: workspace.plan, baseModules: workspace.modules,
      mergedTasks: next.proposal.tasks, modules: next.modules, diff,
      selection: allRefineSelection(diff),
    });
    if (next.module_id) onFocusModule(next.module_id);
    setMessage('细化完成：新增 ' + diff.added_task_ids.length + ' · 删除 ' + diff.removed_task_ids.length
      + ' · 调整 ' + diff.changed_task_ids.length + '；请逐项采纳。');
  }

  function applyRefine() {
    if (!refine) return;
    if (workspace.plan !== refine.basePlan || workspace.modules !== refine.baseModules) {
      setMessage('草稿在细化期间发生变化，请重新细化。');
      setRefine(null);
      return;
    }
    const nextPlan = applyRefineDiff(refine.basePlan, refine.mergedTasks, refine.selection);
    update((previous) => ({
      ...previous, plan: nextPlan, modules: refine.modules,
      edited: true, orchestrated: false, source: null,
    }));
    publish(null);
    setRefine(null);
    setMessage('已采纳选中的细化变更；请检查模块与全局校验。');
  }

  function toggleRefine(field: keyof RefineSelection, id: string) {
    if (!refine) return;
    const current = refine.selection[field];
    setRefine({
      ...refine,
      selection: {
        ...refine.selection,
        [field]: current.includes(id) ? current.filter((item) => item !== id) : [...current, id],
      },
    });
  }

  function moveTask(taskId: string, moduleId: string | null) {
    update((previous) => ({
      ...previous,
      plan: assignTaskModule(previous.plan, taskId, moduleId),
      edited: true, orchestrated: false,
    }));
    publish(null);
  }

  function toggleLock(taskId: string) {
    update((previous) => {
      const locked = new Set(previous.lockedTaskIds ?? []);
      if (locked.has(taskId)) locked.delete(taskId);
      else locked.add(taskId);
      return { ...previous, lockedTaskIds: [...locked].sort() };
    });
  }

  function useCandidate() {
    if (!candidate || !run || !binding || !specMatches || candidate.specId !== spec?.id) return;
    update((previous) => ({ ...previous, plan: candidate.proposal, modules: normalizeModules(candidate.modules),
      lockedTaskIds: [], edited: false, orchestrated: false, source: null, planningRunId: run.id, layout: emptyLayout() }));
    remember({ ...binding, origin: { id: run.id, specId: candidate.specId, policy: run.config_snapshot.policy ?? null } });
    setCandidate(null);
    setOrchestratedPlan(null);
    onFocusModule(null);
    publish(null);
    setMessage(candidate.modules ? '模块与粗任务已合并到草稿。' : '候选任务已载入。');
  }

  function planInput() {
    if (!spec || !planReady) throw new Error('请先保存当前规格，补全任务并处理阻断问题。');
    return { spec_revision_id: spec.id, tasks: normalizeContractText(workspace.plan).tasks,
      policy: origin ? origin.policy : policy() };
  }

  async function orchestrate() {
    const result = await api.orchestrate(planInput());
    if (latest.current.spec !== workspace.spec || latest.current.plan !== workspace.plan) {
      setMessage('草稿在编排期间发生变化，请重新编排。');
      return;
    }
    publish({ workspace, result });
    setOrchestratedPlan(workspace.plan);
    setMessage(result.validation_report.valid ? '服务端编排完成。' : '服务端发现校验问题。');
  }

  function layoutInput(revision: number) {
    const encoded = encodeLayout(workspace.layout);
    const taskIds = new Set(workspace.plan.tasks.map((task) => task.task_id));
    return { ...encoded, expected_revision: revision,
      positions: Object.fromEntries(Object.entries(encoded.positions).filter(([id]) => taskIds.has(id))),
      viewport: encoded.viewport ?? { x: 0, y: 0, zoom: 1 } };
  }

  /** 默认名称由产品名与下一个版本号拼成，保存前可在弹窗里改写。 */
  function suggestedName() {
    const suffix = 'v' + (head ? head.revision + 1 : 1);
    const prefix = content ? content.product_name.slice(0, 80 - suffix.length - 3) + ' · ' : '';
    return prefix + suffix;
  }

  async function confirmName() {
    const name = (naming ?? '').trim();
    if (!name || !canSave) return;
    if (await act(() => savePlan(name))) setNaming(null);
  }

  async function savePlan(name: string) {
    if (!binding || !canSave) return;
    const { expected_revision, ...layout } = layoutInput(0);
    const data: SavePlanRequest = { ...planInput(), name, planning_run_id: origin?.id,
      confirmed_assumption_ids: confirmedIds.map((id) => id.trim()),
      modules: normalizeModules(workspace.modules),
      // The backend binds this initial layout to the newly created revision.
      layout: { ...layout, plan_revision_id: head?.id ?? binding.projectId, revision: expected_revision } };
    const revision = head
      ? await api.appendPlan(head.plan_id, { ...data, expected_revision: head.revision, parent_revision_id: head.id })
      : (await api.createPlan(binding.projectId, data)).revision;
    setHead(revision);
    setViewed(revision);
    setHistory((items) => [revision, ...items]);
    setServerLayout(null);
    remember({ ...binding, planId: revision.plan_id });
    onViewVersion(null);
    setMessage('已保存服务端计划 v' + revision.revision + (revision.name ? ' · ' + revision.name : '')
      + ' · ' + revision.source + ' / ' + revision.origin_mode);
    if (latest.current.spec === workspace.spec && latest.current.plan === workspace.plan) {
      publish({ workspace, result: { ...revision, input_hash: revision.validation_report.input_hash } });
    }
  }

  async function loadLayout() {
    if (!head) return;
    const [revision, layout] = await Promise.all([api.revision(head.id), api.layout(head.id)]);
    setViewed(revision);
    setServerLayout(layout);
    setMessage('已读取布局版本 ' + layout.revision + '。');
  }

  async function openVersion(id: string) {
    if (!id) {
      setViewed(null);
      setServerLayout(null);
      onViewVersion(null);
      return;
    }
    const revision = await api.revision(id);
    setViewed(revision);
    let layout: Layout | null = null;
    try {
      const remote = await api.layout(id);
      setServerLayout(remote);
      layout = decodeLayout(remote) ?? null;
    } catch {
      setServerLayout(null);
    }
    onViewVersion({ revision, layout });
    setMessage('正在查看服务端计划 v' + revision.revision + '。');
  }

  function backToDraft() {
    setViewed(null);
    setServerLayout(null);
    onViewVersion(null);
  }

  const tasksById = (tasks: Workspace['plan']['tasks']) =>
    Object.fromEntries(tasks.map((task) => [task.task_id, task]));
  const layoutMatches = !!specMatches && !!viewed && viewed.id === head?.id &&
    viewed.spec_revision_id === spec?.id && equal(tasksById(viewed.tasks), tasksById(normalizeContractText(workspace.plan).tasks));

  function refineGroup(field: keyof RefineSelection, title: string, ids: string[], lookup: Task[]) {
    if (!ids.length) return null;
    return <fieldset className="refine-group">
      <legend>{title} <span className="muted">{ids.length}</span></legend>
      {ids.map((id) => {
        const task = lookup.find((item) => item.task_id === id);
        return <label key={id}>
          <input type="checkbox" checked={refine?.selection[field].includes(id) ?? false}
            onChange={() => toggleRefine(field, id)} />
          <span>{task?.name || id}</span>
        </label>;
      })}
    </fieldset>;
  }

  return <details className="panel backend-panel" onToggle={(event) => {
    if (event.currentTarget.open && binding && !ready && !failure) void act(() => refresh(binding));
  }}>
    <summary>后端工作区{binding && ready ? ' · 已连接' : ''}</summary>
    {failure && <p className="error backend-error" role="alert">{failure}</p>}
    {message && <p role="status">{message}</p>}
    <fieldset disabled={busy}>
      {!binding ? <div className="actions">
        <button onClick={() => void act(async () => {
          const created = await api.createProject(project.name);
          const target = { projectId: created.id };
          remember(target);
          await refresh(target);
        })}>创建同名服务端项目</button>
        <button onClick={() => void act(async () => {
          const result = await api.projects();
          setRemoteProjects(result.items);
          setRemoteCursor(result.next_cursor);
        })}>查看服务端项目</button>
        {remoteProjects && <select aria-label="关联已有服务端项目" value="" onChange={(event) => {
          const target = { projectId: event.target.value };
          void act(async () => { remember(target); await refresh(target); });
        }}>
          <option value="" disabled>{remoteProjects.length ? '关联已有服务端项目' : '服务端暂无项目'}</option>
          {remoteProjects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>}
        {remoteCursor && <button onClick={() => void act(async () => {
          const result = await api.projects(remoteCursor);
          setRemoteProjects((items) => [...(items ?? []), ...result.items]);
          setRemoteCursor(result.next_cursor);
        })}>加载更多项目</button>}
      </div> : <>
        <ol className="backend-steps" aria-label="计划流程">
          <li className="backend-step" data-state={stepState(1)}>
            <span className="step-index" aria-hidden="true">1</span>
            <div className="step-body">
              <div className="step-head">
                <strong>规格</strong>
                <span className="muted">{specMatches ? '规格 v' + spec?.revision + ' 已同步'
                  : (ready ? '当前规格未同步' : '尚未读取服务端版本')}</span>
              </div>
              {!specMatches && <div className="actions">
                <button disabled={!ready || !validSpec} onClick={() => void act(saveSpec)}>保存规格版本</button>
                {spec && <button onClick={() => {
                  update((previous) => ({ ...previous, spec: spec.content, edited: true, orchestrated: false }));
                  publish(null);
                }}>载入服务端规格 v{spec.revision}</button>}
              </div>}
            </div>
          </li>
          <li className="backend-step" data-state={stepState(2)}>
            <span className="step-index" aria-hidden="true">2</span>
            <div className="step-body">
              <div className="step-head">
                <strong>规划</strong>
                <span className="muted">{running ? '进行中' : '生成候选任务'}</span>
              </div>
              <details className="backend-section backend-planning-options">
                <summary>
                  <span className="options-label">规划设置</span>
                  <span className="options-values">{optionsSummary}</span>
                </summary>
                <label>规划范围 <select aria-label="规划范围" value={scope} onChange={(event) => {
                  const next = event.target.value as 'FULL' | 'OUTLINE';
                  setScope(next);
                  setFixture((current) => current === fixtureDefaults.FULL || current === fixtureDefaults.OUTLINE
                    || !current.trim() ? fixtureDefaults[next] : current);
                }}>
                  <option value="OUTLINE">模块草案（先粗后细）</option>
                  <option value="FULL">完整任务（一次生成）</option>
                </select></label>
                {scope === 'FULL' && <label>任务粒度 <select value={granularity} onChange={(event) => setGranularity(event.target.value as Granularity)}>
                  <option value="coarse">粗略</option><option value="standard">标准</option><option value="fine">细致</option>
                </select></label>}
                {scope === 'OUTLINE' && <p className="muted">先生成 5–12 个模块与每模块一个粗任务；模块细化在后续步骤进行。</p>}
                <label>额外约束（每行一项）<textarea value={constraints} onChange={(event) => setConstraints(event.target.value)} /></label>
                <label>规划策略 JSON<textarea value={policyText} onChange={(event) => {
                  setPolicyText(event.target.value);
                  publish(null);
                }} /></label>
                {origin && <p className="muted">当前候选任务使用其规划运行的策略快照。</p>}
              </details>
              <div className="actions">
                <label>规划模式 <select aria-label="规划模式" value={mode} onChange={(event) => setMode(event.target.value as PlanningMode)}>
                  <option value="REAL">真实模型</option><option value="TEST">测试样例</option>
                </select></label>
                {mode === 'TEST' && <label>样例 ID <input value={fixture} onChange={(event) => setFixture(event.target.value)} /></label>}
                <button className="primary" disabled={!!pending || !ready || !specMatches || (mode === 'TEST' && !fixture.trim())}
                  onClick={() => void act(generate)}>发起规划</button>
                {pending && !busy && <button onClick={() => void act(() => followRun(pending))}>继续查询规划结果</button>}
              </div>
              {run && <div className="backend-run" role="status">
                <p>{statusLabels[run.status]} · {run.mode}
                  {pending && (run.status === 'RUNNING' || run.status === 'QUEUED')
                    ? ' · 已等待 ' + Math.max(0, Math.floor((now - Date.parse(run.created_at)) / 1000)) + ' 秒'
                    : ' · ' + run.attempt_count + ' 次尝试'}
                </p>
                {run.error && <p>{run.error.code} · {run.error.message}</p>}
                {run.proposal?.blocking_questions.map((question, index) => <p key={index}>{question}</p>)}
                {run.validation_report?.errors.map((issue, index) => <p key={index}>{issue.path} {issue.message}</p>)}
              </div>}
            </div>
          </li>
          <li className="backend-step" data-state={stepState(3)}>
            <span className="step-index" aria-hidden="true">3</span>
            <div className="step-body">
              <div className="step-head">
                <strong>模块与合并</strong>
                <span className="muted">{candidate
                  ? (candidate.modules?.length
                    ? candidate.modules.length + ' 个模块 · ' + candidate.proposal.tasks.length + ' 个粗任务'
                    : candidate.proposal.tasks.length + ' 项待应用')
                  : '等待规划结果'}</span>
              </div>
              {candidate ? <>
                {candidate.modules?.length ? <ul className="module-cards" aria-label="模块草案">
                  {candidate.modules.map((module) => <li className="module-card" key={module.module_id}>
                    <div className="module-card-head">
                      <strong>{module.name}</strong>
                      <span className="module-complexity" title={'复杂度 ' + module.complexity}>{complexityLabels[module.complexity]}</span>
                    </div>
                    <p className="muted">{module.module_id} · {module.requirement_ids.length} 个需求 ·
                      {candidate.proposal.tasks.filter((task) => task.module_id === module.module_id).length} 个粗任务
                      {module.depends_on.length ? ' · 依赖 ' + module.depends_on.join('、') : ''}</p>
                    <p className="module-outputs">{module.outputs.map((output) => output.id).join(' · ')}</p>
                  </li>)}
                </ul> : null}
                <div className="actions">
                  <button className="primary" disabled={!specMatches || candidate.specId !== spec?.id}
                    onClick={() => void act(async () => useCandidate())}>
                    {candidate.modules?.length
                      ? '合并 ' + candidate.modules.length + ' 个模块与粗任务到草稿'
                      : '用 ' + candidate.proposal.tasks.length + ' 项候选任务替换当前草稿'}
                  </button>
                </div>
              </> : <p className="muted">规划完成后在此合并模块与粗任务，或直接在右侧手动创建任务。</p>}
            </div>
          </li>
          <li className="backend-step" data-state={stepState(4)}>
            <span className="step-index" aria-hidden="true">4</span>
            <div className="step-body">
              <div className="step-head">
                <strong>合并与编排</strong>
                <span className="muted">{orchestratedPlan === workspace.plan ? '已生成批次'
                  : !planReady ? '需先补全任务' : moduleCheck.issues.length ? '模块需先修复' : '可以编排'}</span>
              </div>
              {modules?.length ? <div className="backend-modules">
                <p className="muted">模块校验 · {moduleCheck.issues.length ? moduleCheck.issues.length + ' 项问题'
                  : (moduleCheck.warnings.length ? moduleCheck.warnings.length + ' 项提醒' : '通过')}</p>
                <ul className="module-cards" aria-label="草稿模块">
                  {modules.map((module) => {
                    const focused = focusModule === module.module_id;
                    const owned = workspace.plan.tasks.filter((task) => task.module_id === module.module_id);
                    return <li className="module-card" key={module.module_id} data-focus={focused || undefined}>
                      <div className="module-card-head">
                        <strong>{module.name}</strong>
                        <span className="module-complexity" title={'复杂度 ' + module.complexity}>{complexityLabels[module.complexity]}</span>
                      </div>
                      <p className="muted">{module.module_id} · {owned.length} 项任务 ·
                        {module.status === 'refined' ? '已细化' : '草案'}</p>
                      <div className="actions">
                        <button aria-pressed={focused} onClick={() => onFocusModule(focused ? null : module.module_id)}>
                          {focused ? '取消聚焦' : '聚焦'}
                        </button>
                        <button disabled={busy || !specMatches || moduleCheck.issues.length > 0}
                          onClick={() => void act(async () => startRefine({ moduleId: module.module_id }))}>
                          AI 细化
                        </button>
                      </div>
                      {owned.length > 0 && <details className="module-task-list">
                        <summary>任务、归属与锁定 <span className="muted">{owned.length}</span></summary>
                        <ul>
                          {owned.map((task) => {
                            const locked = (workspace.lockedTaskIds ?? []).includes(task.task_id);
                            return <li className="module-task" key={task.task_id}>
                              <label className="module-task-lock">
                                <input type="checkbox" aria-label={'锁定 ' + task.task_id} checked={locked}
                                  onChange={() => toggleLock(task.task_id)} />锁定
                              </label>
                              <span className="module-task-name">{task.name || task.task_id}</span>
                              <select aria-label={'归属 ' + task.task_id} value={task.module_id ?? ''}
                                onChange={(event) => moveTask(task.task_id, event.target.value || null)}>
                                <option value="">无归属</option>
                                {modules.map((item) => <option key={item.module_id} value={item.module_id}>{item.name}</option>)}
                              </select>
                              <button disabled={busy || locked || moduleCheck.issues.length > 0}
                                onClick={() => void act(async () => startRefine({ taskId: task.task_id }))}>
                                细化任务
                              </button>
                            </li>;
                          })}
                        </ul>
                      </details>}
                    </li>;
                  })}
                </ul>
                {refine && <div className="backend-refine" role="region" aria-label="细化差异">
                  <p><strong>细化结果</strong> · {refine.moduleId ?? refine.taskId} ·
                    新增 {refine.diff.added_task_ids.length} · 删除 {refine.diff.removed_task_ids.length} ·
                    调整 {refine.diff.changed_task_ids.length}</p>
                  {refineGroup('added', '新增任务', refine.diff.added_task_ids, refine.mergedTasks)}
                  {refineGroup('removed', '删除任务', refine.diff.removed_task_ids, refine.basePlan.tasks)}
                  {refineGroup('changed', '调整任务', refine.diff.changed_task_ids, refine.mergedTasks)}
                  <div className="actions">
                    <button className="primary" disabled={busy} onClick={applyRefine}>采纳选中变更</button>
                    <button disabled={busy} onClick={() => setRefine(null)}>放弃细化</button>
                  </div>
                </div>}
                {moduleCheck.issues.length > 0 && <ul className="module-issues" role="alert">
                  {moduleCheck.issues.map((issue, index) => <li key={index}>{issue.path} · {issue.message}</li>)}
                </ul>}
                {moduleCheck.warnings.length > 0 && <ul className="module-issues muted">
                  {moduleCheck.warnings.map((issue, index) => <li key={index}>{issue.path} · {issue.message}</li>)}
                </ul>}
                <div className="actions">
                  <button onClick={() => {
                    onFocusModule(null);
                    update((previous) => ({ ...previous, modules: undefined, lockedTaskIds: [] }));
                  }}>移除模块标注</button>
                </div>
              </div> : <p className="muted">当前草稿没有模块契约；完整任务流程仍可直接编排与保存。</p>}
              <div className="actions">
                <button disabled={!planReady} onClick={() => void act(orchestrate)}>服务端编排</button>
              </div>
              {orchestratedPlan === workspace.plan && <p className="muted">结果已同步到右侧画布。</p>}
            </div>
          </li>
          <li className="backend-step" data-state={stepState(5)}>
            <span className="step-index" aria-hidden="true">5</span>
            <div className="step-body">
              <div className="step-head">
                <strong>保存版本</strong>
                <span className="muted">{head ? '已保存 v' + head.revision + (head.name ? ' · ' + head.name : '')
                  : '尚未保存'}
                  {saveBlocker ? ' · ' + saveBlocker : ''}</span>
              </div>
              <div className="actions">
                <button disabled={!canSave} title={saveBlocker ?? '确认假设后保存为不可变版本'}
                  onClick={() => setNaming(suggestedName())}>保存计划版本</button>
              </div>
              {criticalAssumptions.length > 0 && <div className="backend-critical" role="alert">
                <strong>关键假设需先补充规格</strong>
                {criticalAssumptions.map((item) => <p key={item.id}>{item.id} · {item.text}</p>)}
              </div>}
              {lowAssumptions.length > 0 && <details className="backend-assumptions" open={pendingIds.length > 0}>
                <summary>确认假设 <span className="muted">{confirmedIds.length} / {lowAssumptions.length}</span></summary>
                {lowAssumptions.map((item, index) => <label className="backend-assumption" key={index}>
                  <input type="checkbox" checked={confirmedIds.includes(item.id)} onChange={(event) =>
                    setConfirmed({ tasks: workspace.plan.tasks, ids: event.target.checked
                      ? [...confirmedIds, item.id] : confirmedIds.filter((id) => id !== item.id) })} />
                  <span><strong>{item.id}</strong> · {item.text}</span>
                </label>)}
              </details>}
            </div>
          </li>
        </ol>
        <details className="backend-section backend-versions">
          <summary>版本与布局 {head && <span className="muted">v{head.revision}</span>}</summary>
          <div className="actions">
            <button onClick={() => void act(() => refresh(binding))}>刷新服务端版本</button>
            {head && <button onClick={() => void act(loadLayout)}>读取服务端布局</button>}
            {layoutMatches && serverLayout && <>
              <button onClick={() => {
                const layout = decodeLayout(serverLayout);
                if (layout) update((previous) => ({ ...previous, layout }));
              }}>应用服务端布局</button>
              <button onClick={() => void act(async () => {
                setServerLayout(await api.saveLayout(serverLayout.plan_revision_id, layoutInput(serverLayout.revision)));
                setMessage('布局已保存。');
              })}>保存布局</button>
            </>}
          </div>
          {history.length > 0 && <div className="actions">
            <select aria-label="服务端计划历史" value={viewed?.id ?? ''} onChange={(event) => {
              const id = event.target.value;
              void act(() => openVersion(id));
            }}>
              <option value="" disabled>查看计划版本</option>
              {history.map((item) => <option key={item.id} value={item.id}>v{item.revision}
                {item.name ? ' · ' + item.name : ''} · {item.source}</option>)}
            </select>
            {viewed && viewed.id !== head?.id && <button onClick={backToDraft}>回到当前草稿</button>}
            {cursor && binding.planId && <button onClick={() => void act(async () => {
              const result = await api.history(binding.planId!, cursor);
              setHistory((items) => [...items, ...result.items]);
              setCursor(result.next_cursor);
            })}>加载更多版本</button>}
            {viewed && <a href={'/api/v1/plan-revisions/' + viewed.id + '/export?format=json'}>导出完整计划包 v{viewed.revision}</a>}
          </div>}
          {viewed && <details>
            <summary>v{viewed.revision}{viewed.name ? ' · ' + viewed.name : ''} · {viewed.source} / {viewed.origin_mode} · {viewed.tasks.length} 项任务</summary>
            <ol>{viewed.ordered_task_ids.map((id) => <li key={id}>{viewed.tasks.find((task) => task.task_id === id)?.name ?? id}</li>)}</ol>
          </details>}
        </details>
      </>}
    </fieldset>
    {namingOpen && createPortal(<div className="version-modal" role="dialog" aria-modal="true"
      aria-labelledby="version-modal-title" onKeyDown={(event) => {
        if (event.key === 'Escape') setNaming(null);
      }} onClick={(event) => {
        if (event.target === event.currentTarget) setNaming(null);
      }}>
      <form className="version-modal-box" onSubmit={(event) => {
        event.preventDefault();
        void confirmName();
      }}>
        <h2 id="version-modal-title">命名计划版本</h2>
        <p className="muted">名称只用于区分版本，不参与计划内容与 hash；留空的名称不会保存。</p>
        <label>
          <span>版本名称</span>
          <input ref={nameInput} value={naming ?? ''} maxLength={80} required
            onChange={(event) => setNaming(event.target.value)} />
        </label>
        <div className="actions">
          <button type="button" aria-label="取消命名" onClick={() => setNaming(null)}>取消</button>
          <button className="primary" type="submit" disabled={busy || !(naming ?? '').trim()}>保存 v{head ? head.revision + 1 : 1}</button>
        </div>
      </form>
    </div>, document.body)}
    {busy && <p role="status">{pending ? '正在查询规划结果，刷新后可继续查询同一请求。' : '正在与后端通信…'}</p>}
  </details>;
}

function equal(left: unknown, right: unknown): boolean {
  function stable(value: unknown): unknown {
    if (Array.isArray(value)) return value.map(stable);
    if (value && typeof value === 'object') {
      const object = value as Record<string, unknown>;
      return Object.fromEntries(Object.keys(object).sort().map((key) => [key, stable(object[key])]));
    }
    return value;
  }
  return JSON.stringify(stable(left)) === JSON.stringify(stable(right));
}
