import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiFailure, backendApi } from './api/client';
import type {
  CapabilityRef, DataBinding, ExecutionPolicy, ExecutionReceipt, ExecutorRegistryDocument, Issue,
  NodeSpec, ResourceBinding, PlanRevisionSummary, WorkflowDefinition, WorkflowDraft, WorkflowDraftSummary, WorkflowPatch,
  WorkflowPlanPreview, WorkflowType, WorkflowValidationReport, WorkflowVersion, WorkflowVersionSummary,
} from './api/generated/contracts';
import { Field, Issues } from './forms';
import { downloadJson } from './storage';
import { WorkflowGraphCanvas } from './workflow-canvas';
import {
  addDataBinding, addEdge, addNode, addResourceBinding, bindingsOf, blankNode, canConnect,
  connectEdge, deleteEdges, deleteNodes, describePatchOperation, duplicateNode, executionPolicyOf,
  inferResourceBindings, insertNodeOnEdge, isNodeLocked, lockedFieldsOf, nextBindingId, nextCopyId, nextNodeId,
  parseFieldSpec, removeDataBinding, removeResourceBinding, resourceKindsFor, setAcceptanceCriteria,
  setInputFields, setNodeConfig, setNodeExecutionPolicy, setNodeLocked, setNodeLockedFields,
  setOutputFields, EXECUTION_PERMISSIONS, FIELD_TYPES,
} from './workflow-edit';
import {
  emptyHistory, recordEdit, redoEdit, undoEdit, type HistoryState,
} from './workflow-history';
import {
  alignNodePositions, groupFramesOf, layoutKey, normalizePositions, scopePositionsOf,
  type AlignMode, type WorkflowGroup,
} from './workflow-layout';
import {
  definitionSummary, groupIssuesByNode, issueNodeId, issuesForScope, layoutScope, nodeDetail,
  nodeKind, nodeLabel, nodePorts, renameNode, scopePrefix, subflowTarget, workflowScopes,
  type Point, type WorkflowNode,
} from './workflow';

type Props = {
  projectId: string;
  theme: 'light' | 'dark';
  notice(message: string): void;
};

type BackendBinding = { projectId?: string; planId?: string };
// 同一计划版本可同时存在两类草稿，按类型记住各自最近打开的那一份。
type WorkflowBinding = {
  workflowId?: string;
  byType?: Partial<Record<WorkflowType, string>>;
};

const bindingKey = (projectId: string) => 'flowstudio.backend.v1.' + projectId;
const workflowKey = (projectId: string) => 'flowstudio.workflow.v1.' + projectId;
const groupsKey = (projectId: string) => 'flowstudio.workflow.groups.v1.' + projectId;

/** 节点注册中心里的分类标题；未登记的分类直接显示原值。 */
const categoryTitles: Record<string, string> = {
  control: '控制与流程',
  operation: '执行动作',
  intelligent: '智能体与模型',
};

function readJson<T>(key: string): T | null {
  try { return JSON.parse(localStorage.getItem(key) ?? 'null') as T | null; } catch { return null; }
}

function writeJson(key: string, value: unknown) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* 恢复失败只影响下次自动打开 */ }
}

/** 记住某个类型最近打开的草稿，两类草稿互不覆盖。 */
function rememberWorkflow(projectId: string, type: WorkflowType, workflowId: string) {
  const key = workflowKey(projectId);
  const stored = readJson<WorkflowBinding>(key) ?? {};
  writeJson(key, {
    ...stored,
    workflowId,
    byType: { ...stored.byType, [type]: workflowId },
  });
}

function describe(error: unknown): string {
  if (error instanceof ApiFailure) return error.detail.message;
  return error instanceof Error ? error.message : '请求失败';
}

type BackendApi = ReturnType<typeof backendApi>;

/** 服务端列表是草稿的唯一真相来源：换浏览器或清缓存后仍能重新发现草稿。 */
async function fetchDraftList(api: BackendApi, projectId: string): Promise<WorkflowDraftSummary[]> {
  const items: WorkflowDraftSummary[] = [];
  let cursor: string | undefined;
  // 草稿数量按项目 × 计划版本 × 类型增长，十页上限足以覆盖正常项目并防止游标异常时死循环。
  for (let page = 0; page < 10; page += 1) {
    const result = await api.listWorkflows(projectId, cursor);
    items.push(...result.items);
    if (!result.next_cursor) break;
    cursor = result.next_cursor;
  }
  return items;
}

function preferredDraftId(
  items: WorkflowDraftSummary[], type: WorkflowType, revisionId: string,
): string | undefined {
  const candidates = items.filter((item) => item.workflow_type === type);
  return candidates.find((item) => item.plan_revision_id === revisionId)?.id ?? candidates[0]?.id;
}

/** 用服务端列表补齐本机记忆，并丢弃已经不存在的草稿 id。 */
function rememberDraftList(
  projectId: string, items: WorkflowDraftSummary[], revisionId: string,
): WorkflowBinding {
  const stored = readJson<WorkflowBinding>(workflowKey(projectId)) ?? {};
  if (!items.length) return stored;
  const valid = new Set(items.map((item) => item.id));
  const byType = { ...stored.byType };
  for (const [type, id] of Object.entries(byType)) {
    if (id && !valid.has(id)) delete byType[type as WorkflowType];
  }
  for (const type of ['software_development', 'application_runtime'] as WorkflowType[]) {
    byType[type] = preferredDraftId(items, type, revisionId) ?? byType[type];
  }
  const next: WorkflowBinding = {
    ...stored,
    workflowId: stored.workflowId && valid.has(stored.workflowId) ? stored.workflowId : undefined,
    byType,
  };
  writeJson(workflowKey(projectId), next);
  return next;
}

export function WorkflowPanel({ projectId, theme, notice }: Props) {
  const [controller] = useState(() => new AbortController());
  const [api] = useState(() => backendApi(controller.signal));
  useEffect(() => () => controller.abort(), [controller]);

  const binding = useMemo(() => readJson<BackendBinding>(bindingKey(projectId)), [projectId]);
  const [revisions, setRevisions] = useState<PlanRevisionSummary[]>([]);
  const [revisionId, setRevisionId] = useState('');
  const revisionRef = useRef('');
  const [workflowType, setWorkflowType] = useState<WorkflowType>('software_development');
  const [serverDrafts, setServerDrafts] = useState<WorkflowDraftSummary[]>([]);
  const [draft, setDraft] = useState<WorkflowDraft | null>(null);
  const [planPreview, setPlanPreview] = useState<WorkflowPlanPreview | null>(null);
  const [previousPreview, setPreviousPreview] = useState<WorkflowPlanPreview | null>(null);
  const [previewRevision, setPreviewRevision] = useState('');
  const [feedback, setFeedback] = useState('');
  const [registry, setRegistry] = useState<NodeSpec[]>([]);
  const [resources, setResources] = useState<CapabilityRef[]>([]);
  const [positions, setPositions] = useState<Record<string, Point>>({});
  // 数据绑定编辑器：来源类型 + 各来源字段；资源挂载编辑器：能力类型 + 引用。
  const [bindingKind, setBindingKind] = useState<DataBinding['source']['kind']>('node_output');
  const [bindingSourceNode, setBindingSourceNode] = useState('');
  const [bindingSourceField, setBindingSourceField] = useState('');
  const [bindingInput, setBindingInput] = useState('');
  const [bindingConstant, setBindingConstant] = useState('');
  const [bindingPointer, setBindingPointer] = useState('');
  const [bindingTarget, setBindingTarget] = useState('');
  const [resourceKind, setResourceKind] = useState<ResourceBinding['kind']>('model');
  const [resourceRef, setResourceRef] = useState('');
  // 视觉分组：纯画布视图，存浏览器本地，不进工作流定义。
  const [groups, setGroups] = useState<WorkflowGroup[]>([]);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [insertType, setInsertType] = useState('llm');
  const layoutRevision = useRef(0);
  // 每次换类型/重新生成都自增；首次加载据此判断自己的结果是否已被用户操作取代。
  const loadSeq = useRef(0);
  const viewport = useRef({ x: 0, y: 0, zoom: 1 });
  const [useModel, setUseModel] = useState(false);
  const [suggestText, setSuggestText] = useState('');
  const [suggestion, setSuggestion] = useState<{ patch: WorkflowPatch; note: string } | null>(null);
  // AI 助手可折叠：有草稿时默认收起，不打扰画布编辑。
  const [assistantOpen, setAssistantOpen] = useState(true);
  const [version, setVersion] = useState<WorkflowVersion | null>(null);
  const [versions, setVersions] = useState<WorkflowVersionSummary[]>([]);
  const [executor, setExecutor] = useState<ExecutorRegistryDocument | null>(null);
  const [executionInputs, setExecutionInputs] = useState<Record<string, string>>({});
  const [executions, setExecutions] = useState<ExecutionReceipt[]>([]);
  const [receipt, setReceipt] = useState<ExecutionReceipt | null>(null);
  const [preview, setPreview] = useState<WorkflowValidationReport | null>(null);
  const [scopeId, setScopeId] = useState('main');
  // 检查器聚焦的节点：与画布选区分开，多选时仍能看到最后点开的那个。
  const [selected, setSelected] = useState<string | null>(null);
  // 画布选区（框选或 Ctrl 点选得到的节点集合）。
  const [selection, setSelection] = useState<string[]>([]);
  const [selectedEdge, setSelectedEdge] = useState<
    { source: string; sourcePort: string; target: string; targetPort: string } | null
  >(null);
  const [history, setHistory] = useState<HistoryState>(emptyHistory);
  // 历史同时存一份 ref：撤销/重做要在同一帧内读到最新栈，避免闭包拿到旧值。
  const historyRef = useRef<HistoryState>(emptyHistory());
  const [issues, setIssues] = useState<Issue[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  // 首次加载计划版本与草稿期间置为 true：此时还没拿到数据，不能把空态当成「没有草稿」。
  const [booting, setBooting] = useState(true);
  const [versionName, setVersionName] = useState('');
  const [nameDraft, setNameDraft] = useState('');
  // 检查器三个标签：节点配置 / 输入输出 / 执行策略。
  const [inspectorTab, setInspectorTab] = useState<'config' | 'io' | 'policy'>('config');
  const fileInput = useRef<HTMLInputElement>(null);

  const definition: WorkflowDefinition | null =
    version?.definition ?? planPreview?.definition ?? draft?.definition ?? null;
  const report: WorkflowValidationReport | null =
    version?.validation_report ?? planPreview?.validation_report ?? preview ?? draft?.validation_report ?? null;
  const scopes = useMemo(() => definition ? workflowScopes(definition) : [], [definition]);
  const scope = useMemo(
    () => scopes.find((item) => item.id === scopeId) ?? scopes[0] ?? null,
    [scopes, scopeId],
  );
  const grouped = useMemo(
    () => definition && report && scope ? groupIssuesByNode(definition, report, scope) : new Map<string, Issue[]>(),
    [definition, report, scope],
  );
  const selectedNode = scope?.nodes.find((node) => node.node_id === selected) ?? null;
  const selectedLocked = selectedNode ? isNodeLocked(selectedNode) : false;
  const selectedIssues = selected ? grouped.get(selected) ?? [] : [];
  // 检查器里错误与警告分开列：同一节点可能同时有阻断问题和「未接线」提示。
  const selectedErrors = selectedIssues.filter((issue) => issue.severity === 'error');
  const selectedWarnings = selectedIssues.filter((issue) => issue.severity === 'warning');
  // 输入输出页签要展示本节点参与的数据绑定，便于对照上游变量与下游消费方。
  const selectedBindings = useMemo(() => {
    if (!scope || !selectedNode) return [];
    return scope.bindings.filter((binding) => binding.target.node_id === selectedNode.node_id
      || (binding.source.kind === 'node_output' && binding.source.node_id === selectedNode.node_id));
  }, [scope, selectedNode]);
  const selectedResources = useMemo(() => {
    if (!definition || !selectedNode) return [];
    return bindingsOf(definition, scopeId).resource
      .filter((binding) => binding.node_id === selectedNode.node_id);
  }, [definition, scopeId, selectedNode]);
  const allowedResourceKinds = selectedNode ? resourceKindsFor(selectedNode.type ?? '') : [];
  const scopeIssues = definition && report && scope
    ? issuesForScope(definition, report, scope.id) : [];
  const errors = scopeIssues.filter((issue) => issue.severity === 'error');
  const warnings = scopeIssues.filter((issue) => issue.severity === 'warning');
  const editable = !version && !planPreview;

  useEffect(() => {
    if (!binding?.planId) {
      setBooting(false);
      return;
    }
    let cancelled = false;
    // 记录进入时的加载序号：用户在中途切换类型或重新生成后，这里的结果不再代表当前选择。
    const seq = loadSeq.current;
    void (async () => {
      try {
        let activeRevision = revisionRef.current;
        try {
          const page = await api.history(binding.planId as string);
          if (cancelled) return;
          setRevisions(page.items);
          activeRevision = activeRevision || page.items[0]?.id || '';
          revisionRef.current = activeRevision;
          setRevisionId(activeRevision);
        } catch (failure) {
          if (!cancelled && !(failure instanceof ApiFailure && failure.detail.code === 'NOT_FOUND')) {
            setError(describe(failure));
          }
        }

        // 服务端列表优先：本机记忆只决定"上次打开哪一份"，不能决定"有哪些草稿"。
        let discovered: WorkflowDraftSummary[] = [];
        try {
          discovered = await fetchDraftList(api, binding.projectId as string);
          if (cancelled) return;
          setServerDrafts(discovered);
          rememberDraftList(projectId, discovered, activeRevision);
        } catch (failure) {
          if (!cancelled) setError(describe(failure));
        }

        const stored = readJson<WorkflowBinding>(workflowKey(projectId)) ?? {};
        const lastOpened = discovered.find((item) => item.id === stored.workflowId);
        const targetId = lastOpened?.id
          ?? preferredDraftId(discovered, lastOpened?.workflow_type ?? 'software_development', activeRevision)
          ?? preferredDraftId(discovered, 'software_development', activeRevision)
          ?? preferredDraftId(discovered, 'application_runtime', activeRevision);
        if (!targetId) return;
        try {
          const loaded = await api.workflow(targetId);
          if (cancelled || seq !== loadSeq.current) return;
          setDraft(loaded);
          // 打开草稿时同步类型选择器，避免界面把「应用运行」草稿标成「软件开发」。
          setWorkflowType(loaded.workflow_type);
          rememberWorkflow(projectId, loaded.workflow_type, loaded.id);
          resetHistory();
          const page = await api.workflowVersions(loaded.id);
          if (!cancelled && seq === loadSeq.current) setVersions(page.items);
        } catch (failure) {
          if (cancelled) return;
          if (failure instanceof ApiFailure && failure.detail.code === 'NOT_FOUND') {
            writeJson(workflowKey(projectId), {});
          } else {
            setError(describe(failure));
          }
        }
      } finally {
        if (!cancelled) setBooting(false);
      }
    })();
    return () => { cancelled = true; };
  }, [api, binding?.planId, binding?.projectId, projectId]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const document = await api.nodeRegistry();
        if (!cancelled) {
          setRegistry(document.nodes);
          setResources(document.resources ?? []);
        }
      } catch (failure) {
        if (!cancelled) setError(describe(failure));
      }
    })();
    return () => { cancelled = true; };
  }, [api]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const document = await api.executionCapabilities();
        if (!cancelled) setExecutor(document);
      } catch {
        /** 执行能力是可选信息；读取失败不阻塞画布。 */
      }
    })();
    return () => { cancelled = true; };
  }, [api]);

  // 冻结版本的历史交接：切换版本时重新读取，并清掉上一版输入与回执。
  useEffect(() => {
    setReceipt(null);
    setExecutionInputs({});
    if (!version) {
      setExecutions([]);
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const page = await api.executionHistory(version.id);
        if (!cancelled) setExecutions(page.items);
      } catch (failure) {
        if (!cancelled) setError(describe(failure));
      }
    })();
    return () => { cancelled = true; };
  }, [api, version?.id]);

  // 布局独立于定义：切换草稿或重新载入时同步坐标与布局版本。
  useEffect(() => {
    if (!draft) return;
    let cancelled = false;
    void (async () => {
      try {
        const layout = await api.workflowLayout(draft.id);
        if (cancelled) return;
        layoutRevision.current = layout.revision;
        viewport.current = layout.viewport;
        setPositions(normalizePositions(layout.positions));
      } catch {
        /* 新草稿还没有布局，保持空坐标即可 */
      }
    })();
    return () => { cancelled = true; };
  }, [api, draft?.id]);

  useEffect(() => {
    if (!definition || scopeId === 'main') return;
    if (!(definition.modules ?? []).some((module) => module.module_id === scopeId)) setScopeId('main');
  }, [definition, scopeId]);

  // 视觉分组是本地视图状态：按项目存浏览器，刷新后仍在，不随草稿保存。
  useEffect(() => {
    setGroups(readJson<WorkflowGroup[]>(groupsKey(projectId)) ?? []);
  }, [projectId]);

  useEffect(() => {
    writeJson(groupsKey(projectId), groups);
  }, [groups, projectId]);

  useEffect(() => {
    setNameDraft(selectedNode?.name ?? '');
  }, [selectedNode]);

  // 换节点时把能力类型切到该节点允许的第一种，避免沿用上一个节点的选择。
  useEffect(() => {
    const kinds = selectedNode ? resourceKindsFor(selectedNode.type ?? '') : [];
    setResourceKind(kinds[0] ?? 'model');
    setResourceRef('');
  }, [selectedNode?.node_id, selectedNode?.type]);

  /**
   * 画布回传选区。
   *
   * 引用要保持稳定，否则 React Flow 的选区监听会在每次渲染重复回调；
   * 内容没变时也不改状态，避免选中态与内部选区来回触发。
   */
  const applySelection = useCallback((ids: string[]) => {
    setSelection((current) => (
      current.length === ids.length && current.every((id) => ids.includes(id)) ? current : ids
    ));
  }, []);

  /** 检查器聚焦：只切换右侧面板的目标节点，不改动画布选区。 */
  function focusNode(id: string | null) {
    setSelected(id);
  }

  /** 换作用域或换定义时清空选区：旧选中的节点在新内容里可能已经不存在。 */
  function resetSelection() {
    setSelected(null);
    setSelection([]);
  }

  // 快捷键：Ctrl+Z 撤销、Ctrl+Shift+Z / Ctrl+Y 重做。
  // 输入框里的浏览器原生撤销在受控组件上不生效，这里统一走画布历史栈。
  useEffect(() => {
    if (!editable) return;
    function onKeyDown(event: KeyboardEvent) {
      if (!event.ctrlKey && !event.metaKey) return;
      const key = event.key.toLowerCase();
      if (key !== 'z' && key !== 'y') return;
      event.preventDefault();
      if (key === 'y' || event.shiftKey) redo();
      else undo();
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  });

  function fail(failure: unknown) {
    setError(describe(failure));
    if (failure instanceof ApiFailure) setIssues(failure.detail.issues);
  }

  async function refreshVersions(workflowId: string) {
    const page = await api.workflowVersions(workflowId);
    setVersions(page.items);
  }

  /** 打开一份既有草稿并把类型、作用域、历史与本机记忆一起切换过去。 */
  function applyLoadedDraft(loaded: WorkflowDraft, message: string) {
    setDraft(loaded);
    setWorkflowType(loaded.workflow_type);
    setVersion(null);
    setScopeId('main');
    resetSelection();
    resetHistory();
    rememberWorkflow(projectId, loaded.workflow_type, loaded.id);
    notice(message);
  }

  async function changeWorkflowType(next: WorkflowType) {
    // 已经打开的类型不用重载；草稿为空时仍要找到该类型的既有草稿。
    if (draft?.workflow_type === next) return;
    loadSeq.current += 1;
    const seq = loadSeq.current;
    setWorkflowType(next);
    setError('');
    setIssues([]);
    setPreview(null);
    // 未应用的草案预览会把画布挡在上一类型的上下文里，切类型时一并清掉。
    setPlanPreview(null);
    setPreviousPreview(null);
    setPreviewRevision('');
    // 先清空上一类型的冻结版本，避免加载期间串台。
    setVersions([]);
    const target = readJson<WorkflowBinding>(workflowKey(projectId))?.byType?.[next]
      ?? preferredDraftId(serverDrafts, next, revisionRef.current);
    if (!target) {
      setDraft(null);
      setVersion(null);
      setScopeId('main');
      resetSelection();
      resetHistory();
      notice('服务端也没有该类型的草稿，点「生成草稿」新建');
      return;
    }
    setBusy(true);
    try {
      const loaded = await api.workflow(target);
      if (seq !== loadSeq.current) return;
      applyLoadedDraft(loaded, '已打开该类型的既有草稿');
      await refreshVersions(loaded.id);
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function createDraft() {
    if (!binding?.projectId || !revisionId) return;
    const seq = ++loadSeq.current;
    setBusy(true);
    setError('');
    setIssues([]);
    setPreview(null);
    try {
      // 服务端已有同计划版本、同类型的草稿时直接打开，不再让按钮停在 422 DUPLICATE_ID。
      const existing = serverDrafts.find((item) => item.plan_revision_id === revisionId
        && item.workflow_type === workflowType);
      if (existing) {
        const loaded = await api.workflow(existing.id);
        if (seq !== loadSeq.current) return;
        applyLoadedDraft(loaded, '已打开服务端已有的该类型草稿');
        await refreshVersions(loaded.id);
        return;
      }
      const created = await api.createWorkflow(binding.projectId, {
        plan_revision_id: revisionId, workflow_type: workflowType,
      });
      if (seq !== loadSeq.current) return;
      applyLoadedDraft(created, created.workflow_type === 'application_runtime'
        ? '已生成应用运行工作流草稿'
        : '已从计划版本生成工作流草稿');
      setServerDrafts(await fetchDraftList(api, binding.projectId));
      await refreshVersions(created.id);
    } catch (failure) {
      // 列表之后又有其他会话创建：重新取一次列表，把重复创建变成打开既有草稿。
      if (failure instanceof ApiFailure && failure.detail.code === 'VALIDATION_FAILED'
        && failure.detail.issues.some((issue) => issue.code === 'DUPLICATE_ID')) {
        try {
          const fresh = await fetchDraftList(api, binding.projectId as string);
          if (seq !== loadSeq.current) return;
          setServerDrafts(fresh);
          const found = fresh.find((item) => item.plan_revision_id === revisionId
            && item.workflow_type === workflowType);
          if (found) {
            const loaded = await api.workflow(found.id);
            if (seq !== loadSeq.current) return;
            applyLoadedDraft(loaded, '已打开服务端已有的该类型草稿');
            await refreshVersions(loaded.id);
            return;
          }
        } catch (retry) {
          fail(retry);
          return;
        }
      }
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function saveDraft() {
    if (!draft) return;
    setBusy(true);
    setError('');
    setIssues([]);
    try {
      const saved = await api.saveWorkflow(draft.id, {
        expected_revision: draft.revision,
        definition: draft.definition,
      });
      setDraft(saved);
      setPreview(null);
      notice('工作流草稿已保存为 v' + saved.revision);
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function suggestPatch() {
    if (!draft || !suggestText.trim()) return;
    setBusy(true);
    setError('');
    setIssues([]);
    try {
      const patch = await api.suggestWorkflowPatch(draft.id, { instruction: suggestText.trim() });
      const diff = await api.previewWorkflowPatch(draft.id, patch);
      setSuggestion({
        patch,
        note: (patch.rationale ? patch.rationale + '　' : '')
          + '（节点 ' + diff.before.node_count + '→' + diff.after.node_count
          + '，边 ' + diff.before.edge_count + '→' + diff.after.edge_count
          + '，绑定 ' + diff.before.data_binding_count + '→' + diff.after.data_binding_count + '）',
      });
      notice('AI 已生成 ' + patch.operations.length + ' 个操作，确认无误后应用');
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function applySuggestion() {
    if (!draft || !suggestion) return;
    setBusy(true);
    setError('');
    setIssues([]);
    try {
      const saved = await api.applyWorkflowPatch(draft.id, suggestion.patch);
      setDraft(saved);
      setPreview(null);
      setSuggestion(null);
      setSuggestText('');
      resetHistory();
      notice('AI 建议已应用，草稿为 v' + saved.revision);
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function checkDefinition() {
    if (!draft) return;
    setBusy(true);
    setError('');
    setIssues([]);
    try {
      const checked = await api.validateWorkflowDefinition({ definition: draft.definition, requirement_ids: [] });
      setPreview(checked);
      notice(checked.valid ? '校验通过，可以冻结' : '校验发现 ' + checked.errors.length + ' 个问题');
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function freezeDraft() {
    if (!draft) return;
    setBusy(true);
    setError('');
    setIssues([]);
    try {
      const frozen = await api.freezeWorkflow(draft.id, {
        expected_revision: draft.revision,
        name: versionName.trim() || null,
      });
      setVersionName('');
      notice('已冻结为 v' + frozen.revision + '（只读）');
      await refreshVersions(draft.id);
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function handOff() {
    if (!version) return;
    setBusy(true);
    setError('');
    setIssues([]);
    try {
      const inputs: Record<string, unknown> = {};
      for (const input of version.definition.inputs ?? []) {
        const raw = (executionInputs[input.id] ?? '').trim();
        if (!raw) continue;
        try {
          inputs[input.id] = JSON.parse(raw);
        } catch {
          inputs[input.id] = raw;
        }
      }
      const created = await api.createExecution({
        version_id: version.id,
        inputs,
        budget: {},
        permissions: [],
      });
      setReceipt(created);
      notice(created.status === 'ACCEPTED'
        ? '已交接执行' + (created.run_id ? '，run_id ' + created.run_id : '')
        : '执行器拒绝了本次交接：' + (created.reason ?? '未说明原因'));
      const page = await api.executionHistory(version.id);
      setExecutions(page.items);
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function openVersion(versionId: string) {
    setBusy(true);
    setError('');
    try {
      const loaded = await api.workflowVersion(versionId);
      setVersion(loaded);
      setPreview(null);
      setScopeId('main');
      resetSelection();
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function exportDefinition() {
    if (!draft) return;
    setBusy(true);
    setError('');
    try {
      if (version) {
        downloadJson('workflow-v' + version.revision + '.json', {
          schema_version: '1.0', definition: version.definition, validation_report: version.validation_report,
        });
      } else {
        downloadJson('workflow-' + draft.id + '.json', await api.exportWorkflow(draft.id));
      }
      notice('已导出工作流 JSON');
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function restoreVersion(versionId: string) {
    if (!draft) return;
    setBusy(true);
    setError('');
    setIssues([]);
    try {
      const restored = await api.restoreWorkflow(draft.id, {
        version_id: versionId,
        expected_revision: draft.revision,
      });
      setDraft(restored);
      setVersion(null);
      setPreview(null);
      setScopeId('main');
      resetSelection();
      resetHistory();
      notice('已恢复为草稿 v' + restored.revision);
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function generatePlanDraft() {
    if (!binding?.projectId || !revisionId) return;
    setBusy(true);
    setError('');
    setIssues([]);
    setPreview(null);
    try {
      const generated = await api.createWorkflowPlan(binding.projectId, {
        plan_revision_id: revisionId,
        mode: useModel ? 'real' : 'deterministic',
      });
      setPlanPreview(generated);
      setPreviousPreview(null);
      setFeedback('');
      setPreviewRevision(revisionId);
      setVersion(null);
      setScopeId('main');
      resetSelection();
      notice(generated.validation_report.valid
        ? '草案已生成，确认后可应用为草稿'
        : '草案已生成，但校验未通过，修正后再应用');
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  async function modifyPlanDraft() {
    if (!binding?.projectId || !planPreview || !previewRevision || !feedback.trim()) return;
    setBusy(true);
    setError('');
    setIssues([]);
    try {
      const generated = await api.createWorkflowPlan(binding.projectId, {
        plan_revision_id: previewRevision,
        mode: 'real',
        previous_draft: planPreview.draft,
        feedback: feedback.trim(),
      });
      setPreviousPreview(planPreview);
      setPlanPreview(generated);
      setVersion(null);
      setScopeId('main');
      resetSelection();
      notice(generated.validation_report.valid
        ? '已按反馈重生成草案，可与上一版对比'
        : '已按反馈重生成草案，但校验未通过');
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  function restorePreviousPreview() {
    if (!previousPreview) return;
    setPlanPreview(previousPreview);
    setPreviousPreview(null);
    setFeedback('');
    setScopeId('main');
    resetSelection();
    notice('已恢复上一版草案');
  }

  async function applyPlanDraft() {
    if (!binding?.projectId || !planPreview || !previewRevision) return;
    // 同一计划版本、同一类型只保留一份草稿：已存在时应用等于覆盖，先确认再动。
    const openDraftRevision = draft && draft.plan_revision_id === previewRevision
      && draft.workflow_type === workflowType ? draft.revision : null;
    const listedRevision = serverDrafts.find((item) => item.plan_revision_id === previewRevision
      && item.workflow_type === workflowType)?.revision ?? null;
    const overwriting = openDraftRevision ?? listedRevision;
    if (overwriting !== null && !window.confirm(
      '该计划版本已有草稿 v' + overwriting + '，应用会用新草案覆盖其内容（已冻结的版本保留）。确定继续？',
    )) return;
    setBusy(true);
    setError('');
    setIssues([]);
    try {
      const applied = await api.applyWorkflowPlan(binding.projectId, {
        plan_revision_id: previewRevision,
        draft: planPreview.draft,
        workflow_type: workflowType,
      });
      setDraft(applied);
      setWorkflowType(applied.workflow_type);
      setPlanPreview(null);
      setPreviewRevision('');
      setVersion(null);
      setScopeId('main');
      resetSelection();
      resetHistory();
      rememberWorkflow(projectId, applied.workflow_type, applied.id);
      notice(overwriting === null
        ? '草案已应用为草稿 v' + applied.revision
        : applied.revision === overwriting
          ? '新草案与此前应用的内容一致，草稿仍为 v' + applied.revision
          : '已用新草案覆盖草稿，当前为 v' + applied.revision);
      setServerDrafts(await fetchDraftList(api, binding.projectId));
      await refreshVersions(applied.id);
    } catch (failure) {
      fail(failure);
    } finally {
      setBusy(false);
    }
  }

  function editDefinition(next: WorkflowDefinition, message: string) {
    if (!draft) return;
    setDraft({ ...draft, definition: next });
    setPreview(null);
    setPlanPreview(null);
    // 逐字输入配置时不弹提示，避免刷屏。
    if (message) notice(message + '；保存草稿后由服务端重新校验');
  }

  /** 同步写入历史栈的 ref 与 state，保证同一帧内读到的是最新栈。 */
  function applyHistory(next: HistoryState) {
    historyRef.current = next;
    setHistory(next);
  }

  /** 服务端整体替换草稿后清空历史：旧快照已不对应新的定义。 */
  function resetHistory() {
    applyHistory(emptyHistory());
  }

  /**
   * 所有内容改动的统一入口：先记录历史再落盘。
   * `coalesceKey` 相同的连续改动（如逐字输入配置）合并为一步，避免撤销一格一格退。
   */
  function commitEdit(
    next: WorkflowDefinition, message: string, coalesceKey?: string,
  ) {
    if (!draft) return;
    applyHistory(recordEdit(
      historyRef.current, { definition: draft.definition, positions }, coalesceKey,
    ));
    editDefinition(next, message);
  }

  /** 撤销/重做：还原定义与画布位置，位置回写服务端布局。 */
  function restoreSnapshot(snapshot: { definition: WorkflowDefinition; positions: Record<string, Point> }) {
    if (!draft) return;
    setDraft({ ...draft, definition: snapshot.definition });
    setPositions(snapshot.positions);
    setPreview(null);
    void saveLayout(snapshot.positions);
  }

  function undo() {
    if (!draft) return;
    const result = undoEdit(historyRef.current, { definition: draft.definition, positions });
    if (!result.snapshot) {
      notice('没有可撤销的改动');
      return;
    }
    applyHistory(result.history);
    restoreSnapshot(result.snapshot);
    notice('已撤销上一步改动');
  }

  function redo() {
    if (!draft) return;
    const result = redoEdit(historyRef.current, { definition: draft.definition, positions });
    if (!result.snapshot) {
      notice('没有可重做的改动');
      return;
    }
    applyHistory(result.history);
    restoreSnapshot(result.snapshot);
    notice('已重做一步改动');
  }

  /** 按注册表规格建节点：浮动节点库点一下就落到画布上。 */
  function createNodeOfType(type: string) {
    if (!draft || !editable) return;
    const spec = registry.find((item) => item.type === type);
    if (!spec) return;
    const id = nextNodeId(draft.definition, scopeId, type);
    commitEdit(addNode(draft.definition, scopeId, blankNode(spec, id)), '已添加 ' + spec.display_name + ' ' + id);
    setSelected(id);
  }

  /** 把选中的节点编成一组：分组只存在于画布视图，不进工作流定义。 */
  function groupSelection() {
    if (selection.length < 2) return;
    const title = '分组 ' + (scopeGroups.length + 1);
    const group: WorkflowGroup = {
      id: 'group-' + Date.now().toString(36),
      title,
      scopeId,
      nodeIds: [...selection],
    };
    setGroups((current) => [...current, group]);
    notice('已把 ' + selection.length + ' 个节点编为一组');
  }

  /** 解散分组：成员节点留在画布上，只去掉外框。 */
  function dissolveGroup(id: string) {
    setGroups((current) => current.filter((group) => group.id !== id));
  }

  /** 在选中的连线上插入节点并自动重连两端。 */
  function insertOnEdge() {
    if (!draft || !editable || !selectedEdge) return;
    if (isLockedInScope(selectedEdge.source) || isLockedInScope(selectedEdge.target)) {
      notice('锁定节点不能插入连线');
      return;
    }
    const spec = registry.find((item) => item.type === insertType);
    if (!spec) return;
    const id = nextNodeId(draft.definition, scopeId, insertType);
    const node = blankNode(spec, id);
    const next = insertNodeOnEdge(draft.definition, scopeId, {
      source_node_id: selectedEdge.source,
      source_port: selectedEdge.sourcePort,
      target_node_id: selectedEdge.target,
      target_port: selectedEdge.targetPort,
    }, node);
    if (next === draft.definition) {
      notice('这条连线不存在或节点没有可用端口');
      return;
    }
    commitEdit(next, '已在连线上插入 ' + spec.display_name + ' ' + id);
    setSelected(id);
    setSelectedEdge(null);
  }

  /** 复制选中节点：新 ID、深拷贝配置，不复制连线。 */
  function duplicateSelected() {
    if (!draft || !editable || !selectedNode) return;
    const id = nextCopyId(draft.definition, scopeId, selectedNode.type ?? 'task');
    const next = duplicateNode(draft.definition, scopeId, selectedNode.node_id, id);
    if (next === draft.definition) {
      notice('复制失败：目标 ID 已存在');
      return;
    }
    commitEdit(next, '已复制节点为 ' + id);
    setSelected(id);
  }

  /** 当前作用域内节点是否被锁定；用于拦截删除、改名与改配置。 */
  function isLockedInScope(nodeId: string): boolean {
    const node = scope?.nodes.find((item) => item.node_id === nodeId);
    return node ? isNodeLocked(node) : false;
  }

  /** 锁定/解锁节点：锁定后不可拖动、删除或改配置。 */
  function toggleLock(nodeId: string) {
    if (!draft || !editable) return;
    const node = scope?.nodes.find((item) => item.node_id === nodeId);
    if (!node) return;
    const locked = !isNodeLocked(node);
    commitEdit(
      setNodeLocked(draft.definition, scopeId, nodeId, locked),
      locked ? '已锁定节点 ' + nodeId : '已解锁节点 ' + nodeId,
    );
  }

  /** 切换节点字段锁：只拦截 AI 补丁，手工编辑仍可用。 */
  function toggleFieldLock(nodeId: string, field: string) {
    if (!draft || !editable || !selectedNode) return;
    const current = lockedFieldsOf(selectedNode);
    const next = current.includes(field)
      ? current.filter((item) => item !== field)
      : [...current, field];
    commitEdit(
      setNodeLockedFields(draft.definition, scopeId, nodeId, next),
      next.includes(field) ? '已锁定字段 ' + field : '已解锁字段 ' + field,
    );
  }

  function connectNodes(source: string, sourcePort: string, target: string, targetPort: string) {
    if (!draft || !editable || !scope) return;
    if (isLockedInScope(source) || isLockedInScope(target)) {
      notice('锁定节点不能连线');
      return;
    }
    const check = canConnect(scope, registry, source, sourcePort, target, targetPort);
    if (!check.ok) {
      notice(check.reason);
      return;
    }
    commitEdit(addEdge(draft.definition, scopeId, connectEdge(source, sourcePort, target, targetPort)), '已连接');
  }

  function removeNodes(ids: string[]) {
    if (!draft || !editable || !ids.length) return;
    // 锁定节点不可删除，与服务端补丁重放保持一致。
    const removable = ids.filter((id) => !isLockedInScope(id));
    const blocked = ids.filter((id) => !removable.includes(id));
    if (blocked.length) notice('节点 ' + blocked.join('、') + ' 已锁定，不能删除');
    if (!removable.length) return;
    commitEdit(deleteNodes(draft.definition, scopeId, removable), '已删除节点');
    if (selected && removable.includes(selected)) setSelected(null);
    // 选区里的节点被删掉后同步移出，避免批量操作指向已经不存在的节点。
    setSelection((current) => current.filter((id) => !removable.includes(id)));
  }

  function removeEdges(list: { source: string; sourcePort: string; target: string; targetPort: string }[]) {
    if (!draft || !editable || !list.length) return;
    // 连线两端只要有一端被锁定就不能删除。
    const removable = list.filter((item) => !isLockedInScope(item.source) && !isLockedInScope(item.target));
    const blocked = list.length - removable.length;
    if (blocked > 0) notice(blocked + ' 条连线涉及锁定节点，未删除');
    if (!removable.length) return;
    commitEdit(deleteEdges(draft.definition, scopeId, removable.map((item) =>
      connectEdge(item.source, item.sourcePort, item.target, item.targetPort))), '已删除连线');
    if (selectedEdge && removable.some((item) => item.source === selectedEdge.source
      && item.sourcePort === selectedEdge.sourcePort
      && item.target === selectedEdge.target && item.targetPort === selectedEdge.targetPort)) {
      setSelectedEdge(null);
    }
  }

  function updateConfig(nodeId: string, config: Record<string, unknown>) {
    if (!draft || !editable) return;
    if (isLockedInScope(nodeId)) {
      notice('节点 ' + nodeId + ' 已锁定，不能修改配置');
      return;
    }
    commitEdit(setNodeConfig(draft.definition, scopeId, nodeId, config), '', 'config:' + nodeId);
  }

  function updateInputFields(nodeId: string, port: string, raw: string) {
    if (!draft || !editable) return;
    if (isLockedInScope(nodeId)) {
      notice('节点 ' + nodeId + ' 已锁定，不能修改输入字段');
      return;
    }
    const spec = parseFieldSpec(raw);
    commitEdit(
      setInputFields(draft.definition, scopeId, nodeId, port, spec.fields, spec.types),
      '', 'fields:' + nodeId + ':' + port,
    );
  }

  /** 声明输出端口字段；输出字段是下游数据绑定的目标契约。 */
  function updateOutputFields(nodeId: string, port: string, raw: string) {
    if (!draft || !editable) return;
    if (isLockedInScope(nodeId)) {
      notice('节点 ' + nodeId + ' 已锁定，不能修改输出字段');
      return;
    }
    const spec = parseFieldSpec(raw);
    commitEdit(
      setOutputFields(draft.definition, scopeId, nodeId, port, spec.fields, spec.types),
      '', 'outfields:' + nodeId + ':' + port,
    );
  }

  /** 新增数据绑定：目标固定为当前节点，来源由编辑器选择。 */
  function createDataBinding() {
    if (!draft || !editable || !selectedNode) return;
    if (isLockedInScope(selectedNode.node_id)) {
      notice('节点已锁定，不能新增数据绑定');
      return;
    }
    const field = bindingTarget.trim();
    if (!field) {
      notice('请填写目标输入字段');
      return;
    }
    let source: DataBinding['source'];
    const kind = bindingKind ?? 'node_output';
    if (kind === 'node_output') {
      if (!bindingSourceNode || !bindingSourceField.trim()) {
        notice('请选择上游节点并填写产出字段');
        return;
      }
      source = { kind: 'node_output', node_id: bindingSourceNode, field: bindingSourceField.trim() };
    } else if (kind === 'workflow_input') {
      if (!bindingInput) {
        notice('请选择全局输入');
        return;
      }
      source = { kind: 'workflow_input', input_id: bindingInput };
    } else if (kind === 'constant') {
      source = { kind: 'constant', value: bindingConstant };
    } else {
      if (!bindingPointer.trim()) {
        notice('请填写规格字段路径');
        return;
      }
      source = { kind: 'spec_field', pointer: bindingPointer.trim() };
    }
    commitEdit(addDataBinding(draft.definition, scopeId, {
      binding_id: nextBindingId(draft.definition, scopeId, 'b'),
      source,
      target: { node_id: selectedNode.node_id, field },
    }), '已新增数据绑定');
    setBindingSourceField('');
    setBindingTarget('');
  }

  function deleteDataBinding(bindingId: string) {
    if (!draft || !editable) return;
    commitEdit(removeDataBinding(draft.definition, scopeId, bindingId), '已删除数据绑定');
  }

  /** 显式挂载能力：引用必须来自注册表或运行配置，凭证不写进工作流。 */
  function createResourceBinding() {
    if (!draft || !editable || !selectedNode) return;
    if (isLockedInScope(selectedNode.node_id)) {
      notice('节点已锁定，不能挂载能力');
      return;
    }
    const ref = resourceRef.trim();
    if (!ref) {
      notice('请选择或填写能力引用');
      return;
    }
    if (!allowedResourceKinds.includes(resourceKind)) {
      notice('该节点不能挂载 ' + resourceKind + ' 能力');
      return;
    }
    commitEdit(addResourceBinding(draft.definition, scopeId, {
      binding_id: nextBindingId(draft.definition, scopeId, 'r'),
      node_id: selectedNode.node_id,
      kind: resourceKind,
      ref,
    }), '已挂载 ' + resourceKind + ' 能力 ' + ref);
    setResourceRef('');
  }

  function deleteResourceBinding(bindingId: string) {
    if (!draft || !editable) return;
    commitEdit(removeResourceBinding(draft.definition, scopeId, bindingId), '已移除能力挂载');
  }

  /** 把配置里的 model_ref/agent_ref/tool_refs 落成显式资源绑定。 */
  function inferSelectedResources() {
    if (!draft || !editable || !selectedNode) return;
    if (isLockedInScope(selectedNode.node_id)) {
      notice('节点已锁定，不能挂载能力');
      return;
    }
    const next = inferResourceBindings(draft.definition, scopeId, selectedNode.node_id);
    if (next === draft.definition) {
      notice('配置里没有可补全的能力引用');
      return;
    }
    commitEdit(next, '已按配置补全能力挂载');
  }

  /** 写执行策略：超时、重试、预算、权限。取值域由契约约束，越界值在前端就被夹紧。 */  function updateExecutionPolicy(nodeId: string, patch: Partial<ExecutionPolicy>) {
    if (!draft || !editable) return;
    if (isLockedInScope(nodeId)) {
      notice('节点 ' + nodeId + ' 已锁定，不能修改执行策略');
      return;
    }
    commitEdit(
      setNodeExecutionPolicy(draft.definition, scopeId, nodeId, patch),
      '', 'policy:' + nodeId,
    );
  }

  /** 写验收条件：工程任务必须至少有一条，删除最后一条会由服务端校验拦下。 */
  function updateAcceptanceCriteria(nodeId: string, criteria: string[]) {
    if (!draft || !editable) return;
    if (isLockedInScope(nodeId)) {
      notice('节点 ' + nodeId + ' 已锁定，不能修改验收条件');
      return;
    }
    commitEdit(
      setAcceptanceCriteria(draft.definition, scopeId, nodeId, criteria),
      '', 'acceptance:' + nodeId,
    );
  }

  /**
   * 批量写回坐标：一次拖动会同时移动整组选中节点。
   *
   * 锁定节点不参与移动；坐标没变化的节点不写回，避免无意义的布局请求。
   */
  function moveNodes(entries: { id: string; point: Point }[]) {
    if (!draft || !editable || !entries.length) return;
    const next = { ...positions };
    const moved: string[] = [];
    for (const entry of entries) {
      if (isLockedInScope(entry.id)) continue;
      const key = layoutKey(scopeId, entry.id);
      const current = next[key];
      if (current && current.x === entry.point.x && current.y === entry.point.y) continue;
      next[key] = { x: entry.point.x, y: entry.point.y };
      moved.push(entry.id);
    }
    if (!moved.length) return;
    // 拖动也进历史：撤销时节点回到拖动前的位置。
    applyHistory(recordEdit(
      historyRef.current, { definition: draft.definition, positions }, 'move:' + moved.join(','),
    ));
    setPositions(next);
    void saveLayout(next);
  }

  /** 按依赖重新布局当前作用域；锁定节点保持原位。 */
  function autoLayout() {
    if (!draft || !editable || !scope) return;
    const fresh = layoutScope(scope);
    const next = { ...positions };
    let changed = false;
    for (const [id, point] of Object.entries(fresh)) {
      if (isLockedInScope(id)) continue;
      const key = layoutKey(scopeId, id);
      const current = next[key];
      if (current && current.x === point.x && current.y === point.y) continue;
      next[key] = point;
      changed = true;
    }
    if (!changed) {
      notice('当前布局已经是最新');
      return;
    }
    applyHistory(recordEdit(
      historyRef.current, { definition: draft.definition, positions }, 'layout:' + scopeId,
    ));
    setPositions(next);
    void saveLayout(next);
    notice('已按依赖重新布局');
  }

  /** 批量对齐：把选中的节点按指定模式重排，坐标写回布局接口。 */
  function alignSelection(mode: AlignMode) {    if (!draft || !editable || selection.length < 2) return;
    const next = alignNodePositions(positions, scopeId, selection, mode);
    if (next === positions) {
      notice('选中的节点还没有保存过坐标，无法对齐');
      return;
    }
    applyHistory(recordEdit(
      historyRef.current, { definition: draft.definition, positions }, 'align:' + mode,
    ));
    setPositions(next);
    void saveLayout(next);
  }

  async function saveLayout(next: Record<string, Point>) {
    if (!draft) return;
    try {
      const saved = await api.saveWorkflowLayout(draft.id, {
        expected_revision: layoutRevision.current,
        positions: next,
        viewport: viewport.current,
      });
      layoutRevision.current = saved.revision;
    } catch (failure) {
      if (failure instanceof ApiFailure && failure.detail.code === 'REVISION_CONFLICT') {
        try {
          const layout = await api.workflowLayout(draft.id);
          layoutRevision.current = layout.revision;
          viewport.current = layout.viewport;
          setPositions(normalizePositions(layout.positions));
          notice('布局已在别处更新，已载入最新布局');
        } catch { /* 读不到就保留本地坐标，下次拖动再写 */ }
        return;
      }
      fail(failure);
    }
  }

  async function importFile(file: File) {
    if (!binding?.projectId) return;
    setBusy(true);
    setError('');
    setIssues([]);
    try {
      const parsed = JSON.parse(await file.text()) as { definition?: unknown };
      if (!parsed || typeof parsed !== 'object' || !parsed.definition) {
        throw new Error('文件里没有 definition，请选择工作流导出文件');
      }
      const created = await api.importWorkflow(binding.projectId, {
        definition: parsed.definition as WorkflowDraft['definition'],
      });
      setDraft(created);
      setWorkflowType(created.workflow_type);
      setVersion(null);
      setPreview(null);
      setScopeId('main');
      resetSelection();
      resetHistory();
      rememberWorkflow(projectId, created.workflow_type, created.id);
      notice('已导入工作流草稿');
      await refreshVersions(created.id);
    } catch (failure) {
      fail(failure instanceof SyntaxError ? new Error('文件不是合法 JSON') : failure);
    } finally {
      setBusy(false);
      if (fileInput.current) fileInput.current.value = '';
    }
  }

  function applyName() {
    if (!draft || !scope || !selectedNode || version) return;
    if (isLockedInScope(selectedNode.node_id)) {
      notice('节点 ' + selectedNode.node_id + ' 已锁定，不能改名');
      return;
    }
    const name = nameDraft.trim();
    if (!name || name === selectedNode.name) return;
    commitEdit(renameNode(draft.definition, scope.id, selectedNode.node_id, name), '节点名称已修改');
  }

  function locate(issue: Issue) {
    if (!definition) return;
    const moduleMatch = /^\/modules\/(\d+)/.exec(issue.path);
    if (moduleMatch) {
      const module = (definition.modules ?? [])[Number(moduleMatch[1])];
      if (module) {
        const target = scopes.find((item) => item.id === module.module_id);
        setScopeId(module.module_id);
        if (target) setSelected(issueNodeId(issue, target, '/modules/' + moduleMatch[1]));
        return;
      }
    }
    if (!scope) return;
    setSelected(issueNodeId(issue, scope, scopePrefix(definition, scope.id)));
  }

  const readiness = report?.readiness;
  const addableSpecs = registry.filter((item) => item.type !== 'subflow' && item.type !== 'task');
  const registrySpec = registry.find((item) => item.type === selectedNode?.type);
  // 浮动节点库按注册中心分类分组展示。
  const pickerGroups = useMemo(() => {
    const buckets = new Map<string, NodeSpec[]>();
    for (const spec of addableSpecs) {
      const list = buckets.get(spec.category) ?? [];
      list.push(spec);
      buckets.set(spec.category, list);
    }
    return [...buckets.entries()].map(([category, specs]) => ({ category, specs }));
  }, [addableSpecs]);
  const scopeGroups = useMemo(
    () => groups.filter((group) => group.scopeId === scopeId),
    [groups, scopeId],
  );
  const scopePositions = useMemo(
    () => scopePositionsOf(positions, scopeId),
    [positions, scopeId],
  );
  const status = planPreview ? '草案预览（未应用）'
    : !draft ? '未生成草稿'
    : !readiness ? '待校验'
      : !readiness.structure_valid ? '结构有错误'
        : !readiness.config_complete ? '配置未完整'
          : readiness.execution_ready ? '可执行' : '草稿（待接入执行器）';

  return <section className="workflow-panel" aria-label="工作流">
    <header className="workflow-heading">
      <div>
        <h1>工作流</h1>
        <p className="muted">
          {binding?.planId
            ? '从已保存的计划版本生成草稿；模块可下钻查看子工作流。'
            : '尚未连接后端计划。先在左侧「版本与布局」保存一个服务端计划版本。'}
        </p>
      </div>
      <div className="actions workflow-actions">
        <label className="workflow-select">计划版本
          <select value={revisionId} onChange={(event) => {
            revisionRef.current = event.target.value;
            setRevisionId(event.target.value);
          }} disabled={!revisions.length || busy}>
            {!revisions.length && <option value="">{booting ? '加载中…' : '暂无服务端计划'}</option>}
            {revisions.map((item) => <option key={item.id} value={item.id}>
              v{item.revision}{item.name ? ' · ' + item.name : ''}
            </option>)}
          </select>
        </label>
        <label className="workflow-select">类型
          {/* 用 workflowType 而不是 draft.workflow_type：切换类型时草稿还在异步加载，
              否则下拉会先显示上一类型的值再跳变。 */}
          <select value={workflowType}
            onChange={(event) => void changeWorkflowType(event.target.value as WorkflowType)}
            disabled={!revisions.length || busy}>
            <option value="software_development">软件开发</option>
            <option value="application_runtime">应用运行</option>
          </select>
        </label>
        <button className="primary" onClick={() => void createDraft()}
          disabled={!binding?.projectId || !revisionId || busy}>生成草稿</button>
        <button onClick={() => void checkDefinition()} disabled={!draft || busy}>校验</button>
        <button onClick={() => void saveDraft()} disabled={!draft || !!version || busy}>保存草稿</button>
        <button onClick={() => void exportDefinition()} disabled={!draft || busy}>导出 JSON</button>
        <button onClick={() => fileInput.current?.click()} disabled={!binding?.projectId || busy}>导入 JSON</button>
        <input ref={fileInput} type="file" accept="application/json,.json" hidden
          aria-label="选择工作流 JSON 文件"
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) void importFile(file);
          }} />
      </div>
    </header>

    <section className="panel workflow-assistant" aria-label="AI 助手">
      <div className="panel-title">
        <div>
          <h2>AI 助手</h2>
          <span className="muted">自然语言生成草案，或按诉求给出局部修改建议</span>
        </div>
        <button onClick={() => setAssistantOpen((current) => !current)} aria-expanded={assistantOpen}>
          {assistantOpen ? '收起' : '展开'}
        </button>
      </div>
      {assistantOpen && <div className="workflow-assistant-body">
        <div className="workflow-assistant-row">
          <label className="workflow-select" title="生成草案时调用真实模型；未配置密钥会返回错误">
            <input type="checkbox" checked={useModel} disabled={busy}
              onChange={(event) => setUseModel(event.target.checked)} /> 调用模型
          </label>
          <button onClick={() => void generatePlanDraft()}
            disabled={!binding?.projectId || !revisionId || busy}
            title="按计划版本生成工作流草案，生成后先看差异再应用">生成草案</button>
          <span className="muted">草案不会直接落库，先预览再应用。</span>
        </div>
        <label className="workflow-assistant-field">修改诉求
          <textarea value={suggestText} maxLength={1000} rows={2}
            placeholder="例如：在后端开发完成后增加一个安全审查 Agent，只有安全检查通过才能进入集成测试"
            disabled={!draft || !!version || busy}
            aria-label="AI 修改诉求"
            onChange={(event) => setSuggestText(event.target.value)}
            onKeyDown={(event) => { if (event.key === 'Enter') void suggestPatch(); }} />
        </label>
        <div className="actions">
          <button onClick={() => void suggestPatch()}
            disabled={!draft || !!version || busy || !suggestText.trim()}
            title="用真实模型按这句话生成操作序列；服务端重放复核通过才返回">按诉求生成建议</button>
          {suggestion && <button onClick={() => void applySuggestion()} disabled={busy}>应用建议</button>}
          {suggestion && <button onClick={() => setSuggestion(null)} disabled={busy}>放弃建议</button>}
        </div>
        {suggestion && <p className="muted workflow-assistant-note">{suggestion.note}</p>}
        {suggestion && <ul className="workflow-patch-ops">
          {suggestion.patch.operations.map((operation, index) =>
            <li key={index}>{describePatchOperation(operation)}</li>)}
        </ul>}
        {planPreview && !version && <>
          <label className="workflow-assistant-field">草案反馈
            <textarea value={feedback} maxLength={1000} rows={2}
              placeholder="描述要改的地方，例如：把 verify 拆成测试与验收两个模块"
              onChange={(event) => setFeedback(event.target.value)} />
          </label>
          <div className="actions">
            <button onClick={() => void modifyPlanDraft()}
              disabled={busy || !feedback.trim() || !useModel}
              title={useModel ? undefined : '按反馈重生成需勾选「调用模型」'}>按反馈重生成</button>
            {previousPreview && <button onClick={restorePreviousPreview} disabled={busy}>恢复上一版</button>}
          </div>
        </>}
      </div>}
    </section>

    {error && <p className="error banner" role="alert">{error}</p>}
    <Issues issues={issues} />

    {!draft && !planPreview ? <section className="empty">
      {booting ? <>
        <h2>正在加载工作流草稿</h2>
        <p>正在读取服务端计划版本与本机记住的草稿…</p>
      </> : <>
        <h2>还没有工作流草稿</h2>
        <p>{binding?.planId
          ? '选择计划版本后点击「生成草稿」。任务数超过 8 项会按阶段折叠成模块。'
          : '连接后端并保存计划版本后，即可在此生成工作流。'}</p>
      </>}
    </section> : <>
      {planPreview && !version && <section className="panel version-banner" role="status">
        <div>
          <strong>草案预览（未保存）</strong>
          <span className="muted">{planPreview.draft.title} · {definitionSummary(planPreview.definition)}</span>
        </div>
        <div className="actions">
          <button className="primary" onClick={() => void applyPlanDraft()}
            disabled={busy || !planPreview.validation_report.valid}>应用为草稿</button>
          <button onClick={() => {
            setPlanPreview(null);
            setPreviousPreview(null);
            setFeedback('');
            setPreviewRevision('');
            setIssues([]);
          }} disabled={busy}>放弃</button>
        </div>
        <span className="muted">要按反馈重生成，请展开上方「AI 助手」。</span>
      </section>}

      {version && <section className="panel version-banner" role="status">
        <div>
          <strong>正在查看冻结版本 v{version.revision}{version.name ? ' · ' + version.name : ''}</strong>
          <span className="muted">只读 · {definitionSummary(version.definition)}</span>
        </div>
        <button onClick={() => { setVersion(null); setScopeId('main'); resetSelection(); }}>回到草稿</button>
      </section>}

      <div className="workflow-status">
        <span className={'badge ' + (report?.valid ? 'plan_valid' : 'plan_invalid')}>{status}</span>
        {draft && !version && <span className="muted">草稿 v{draft.revision}</span>}
        {definition && <span className="muted">{definitionSummary(definition)}</span>}
        {report && <span className="muted">{report.errors.length} 错误 · {report.warnings.length} 警告</span>}
      </div>

      <div className="workflow-layout">
        <div className="workflow-main">
          <nav className="workflow-breadcrumb" aria-label="工作流层级">
            <button className="link" aria-current={scope?.id === 'main' ? 'page' : undefined}
              onClick={() => { setScopeId('main'); resetSelection(); }}>主工作流</button>
            {scope && scope.id !== 'main' && <>
              <span aria-hidden="true">/</span>
              <span>{scope.title}</span>
              <span className="muted">{scope.nodes.length} 个节点</span>
            </>}
          </nav>
          {editable && addableSpecs.length > 0 && <div className="workflow-toolbar">
            <button onClick={undo} disabled={busy || !history.past.length}
              title="撤销上一步（Ctrl+Z）">撤销</button>
            <button onClick={redo} disabled={busy || !history.future.length}
              title="重做（Ctrl+Shift+Z）">重做</button>
            <button onClick={autoLayout} disabled={busy}
              title="按依赖层级重新排列当前作用域的节点；锁定节点保持原位">自动布局</button>
            <span className="muted">拖动节点调整布局；拖端口连线；Shift 拖拽框选、Ctrl 点选多选；Delete 删除选中</span>
          </div>}
          {editable && selection.length > 1 && <div className="workflow-toolbar" role="group" aria-label="批量操作">
            <span className="muted">已选中 {selection.length} 个节点</span>
            <button onClick={() => alignSelection('left')} disabled={busy}
              title="把选中的节点贴到最左侧">左对齐</button>
            <button onClick={() => alignSelection('top')} disabled={busy}
              title="把选中的节点贴到最上边">顶对齐</button>
            <button onClick={() => alignSelection('row')} disabled={busy}
              title="把选中的节点排成一行">横向排列</button>
            <button onClick={() => alignSelection('column')} disabled={busy}
              title="把选中的节点排成一列">纵向排列</button>
            <button onClick={groupSelection} disabled={busy}
              title="给选中的节点加一个分组外框（只影响画布视图）">编组</button>
            <button onClick={() => removeNodes(selection)} disabled={busy}
              title="删除选中的全部节点">删除选中</button>
          </div>}
          {scopeGroups.length > 0 && <div className="workflow-toolbar" role="group" aria-label="视觉分组">
            <span className="muted">分组</span>
            {scopeGroups.map((group) => <span key={group.id} className="workflow-group-chip">
              {group.title}（{group.nodeIds.length}）
              <button className="link" onClick={() => dissolveGroup(group.id)}
                title="解散分组，节点保留在画布上">解散</button>
            </span>)}
          </div>}
          {editable && selectedEdge && <div className="workflow-toolbar" role="group" aria-label="连线操作">
            <span className="muted">已选中连线 {selectedEdge.source}.{selectedEdge.sourcePort}
              → {selectedEdge.target}.{selectedEdge.targetPort}</span>
            <label>插入节点
              <select value={insertType} onChange={(event) => setInsertType(event.target.value)} disabled={busy}>
                {addableSpecs.map((item) => <option key={item.type} value={item.type}>{item.display_name}</option>)}
              </select>
            </label>
            <button onClick={insertOnEdge} disabled={busy}
              title="拆掉原连线，改为「源 → 新节点 → 目标」">在连线上插入节点</button>
            <button onClick={() => removeEdges([selectedEdge])} disabled={busy}
              title="删除这条连线（两端节点保持不动）">删除连线</button>
            <button className="link" onClick={() => setSelectedEdge(null)}>取消选择</button>
          </div>}
          {definition && report && scope
            ? <div className="workflow-canvas-area">
              <WorkflowGraphCanvas definition={definition} report={report} scope={scope}
              selection={selection} selectedEdge={selectedEdge} theme={theme} positions={scopePositions} editable={editable}
              focus={focusNode} onSelection={applySelection} selectEdge={setSelectedEdge}
              drill={(moduleId) => { setScopeId(moduleId); resetSelection(); }}
              moveNodes={moveNodes} connect={connectNodes}
              removeNodes={removeNodes} removeEdges={removeEdges}
              groups={scopeGroups}
              canConnect={(source, sourcePort, target, targetPort) =>
                canConnect(scope, registry, source, sourcePort, target, targetPort).ok
                && !isLockedInScope(source) && !isLockedInScope(target)} />
              {editable && addableSpecs.length > 0 && <div className="workflow-node-picker">
                <button className="workflow-node-picker-toggle" aria-expanded={pickerOpen}
                  aria-haspopup="menu" onClick={() => setPickerOpen((current) => !current)}>节点库</button>
                {pickerOpen && <div className="workflow-node-picker-menu" role="menu" aria-label="节点类型">
                  {pickerGroups.map((group) => <div key={group.category} className="workflow-node-picker-group">
                    <h4>{categoryTitles[group.category] ?? group.category}</h4>
                    {group.specs.map((spec) => <button key={spec.type} role="menuitem"
                      disabled={busy}
                      onClick={() => { createNodeOfType(spec.type); setPickerOpen(false); }}>
                      <strong>{spec.display_name}</strong>
                      <span className="muted">{spec.description}</span>
                    </button>)}
                  </div>)}
                </div>}
              </div>}
            </div>
            : null}
        </div>

        <aside className="workflow-side">
          {selectedNode && scope ? <section className="panel workflow-inspector" aria-label="节点详情">
            <div className="panel-title">
              <div>
                <h2>{selectedNode.name || selectedNode.node_id}</h2>
                <span className="muted">{nodeLabel(selectedNode)} · {selectedNode.node_id}</span>
              </div>
              <button onClick={() => setSelected(null)}>关闭</button>
            </div>
            {editable && <div className="actions workflow-inspector-actions">
              <button onClick={duplicateSelected} disabled={busy}
                title="复制为独立副本：新 ID、深拷贝配置、不复制连线">复制节点</button>
              <button onClick={() => toggleLock(selectedNode.node_id)} disabled={busy}
                aria-pressed={selectedLocked}
                title={selectedLocked ? '解锁后可继续编辑该节点' : '锁定后不可拖动、删除或改配置'}>
                {selectedLocked ? '解锁节点' : '锁定节点'}
              </button>
            </div>}
            {selectedLocked && <p className="muted workflow-locked-note">节点已锁定：不能改名、改配置、拖动或删除。</p>}
            <div className="workflow-tabs" role="tablist" aria-label="节点检查器">
              {([['config', '节点配置'], ['io', '输入输出'], ['policy', '执行策略']] as const).map(([key, label]) =>
                <button key={key} role="tab" type="button"
                  aria-selected={inspectorTab === key}
                  className={inspectorTab === key ? 'workflow-tab active' : 'workflow-tab'}
                  onClick={() => setInspectorTab(key)}>{label}</button>)}
            </div>
            {inspectorTab === 'config' && <>
              {editable && <Field label="节点名称">
                <input value={nameDraft} maxLength={120} disabled={selectedLocked}
                  onChange={(event) => setNameDraft(event.target.value)}
                  onBlur={applyName} onKeyDown={(event) => { if (event.key === 'Enter') applyName(); }} />
              </Field>}
              {nodeDetail(selectedNode) && <p className="muted">{nodeDetail(selectedNode)}</p>}
              {editable && !selectedLocked && selectedNode.type !== 'task' && registrySpec && schemaFields(registrySpec).length > 0
                ? <div className="workflow-config-form">
                  {schemaFields(registrySpec).map(({ key, schema, required }) => <Field
                    key={key} label={key + (required ? ' *' : '')}>
                    <ConfigInput name={key} schema={schema}
                      value={(selectedNode.config as Record<string, unknown> | undefined)?.[key]}
                      onChange={(next) => {
                        const config = { ...(selectedNode.config as Record<string, unknown> | undefined) };
                        if (next === null || next === undefined) delete config[key];
                        else config[key] = next;
                        updateConfig(selectedNode.node_id, config);
                      }} />
                  </Field>)}
                </div>
                : <pre className="workflow-config">{JSON.stringify(selectedNode.config, null, 2)}</pre>}
              {editable && !selectedLocked && <div className="workflow-bindings">
                <h3>字段锁</h3>
                <p className="muted">锁定后 AI 补丁不能修改该字段；手工编辑不受影响。</p>
                <div className="workflow-fields">
                  {(['name', ...Object.keys((selectedNode.config as Record<string, unknown> | undefined) ?? {})])
                    .map((field) => <label key={field} className="workflow-lock-field">
                      <input type="checkbox"
                        checked={lockedFieldsOf(selectedNode).includes(field)}
                        onChange={() => toggleFieldLock(selectedNode.node_id, field)} />
                      {field}
                    </label>)}
                  {lockedFieldsOf(selectedNode).length > 0 && <button className="link"
                    onClick={() => commitEdit(setNodeLockedFields(draft?.definition ?? definition!, scopeId,
                      selectedNode.node_id, []), '已清空字段锁')}>清空字段锁</button>}
                </div>
              </div>}
              {nodeKind(selectedNode) === 'subflow' && subflowTarget(selectedNode) &&
                <button className="primary" onClick={() => {
                  const target = subflowTarget(selectedNode);
                  if (target) { setScopeId(target); resetSelection(); }
                }}>进入模块</button>}
              {allowedResourceKinds.length > 0 && <div className="workflow-bindings">
                <h3>能力挂载</h3>
                {selectedResources.length > 0
                  ? <ul>{selectedResources.map((binding) => <li key={binding.binding_id}>
                    <code>{binding.kind}</code>
                    <span>{binding.ref}（{binding.binding_id}）</span>
                    {editable && !selectedLocked && <button className="link"
                      onClick={() => deleteResourceBinding(binding.binding_id)}>移除</button>}
                  </li>)}</ul>
                  : <p className="muted">尚未挂载能力；未挂载的 task/llm/agent/tool 只能作草稿。</p>}
                {editable && !selectedLocked && <div className="workflow-fields">
                  <Field label="能力类型">
                    <select value={resourceKind}
                      onChange={(event) => setResourceKind(event.target.value as ResourceBinding['kind'])}>
                      {allowedResourceKinds.map((kind) => <option key={kind} value={kind}>{kind}</option>)}
                    </select>
                  </Field>
                  <Field label="能力引用">
                    <input value={resourceRef} maxLength={120}
                      list={'resource-options-' + selectedNode.node_id}
                      placeholder={resources.some((item) => item.kind === resourceKind)
                        ? '选择已登记资源' : '未登记资源；可通过环境变量补充'}
                      onChange={(event) => setResourceRef(event.target.value)} />
                  </Field>
                  <datalist id={'resource-options-' + selectedNode.node_id}>
                    {resources.filter((item) => item.kind === resourceKind)
                      .map((item) => <option key={item.kind + ':' + item.ref} value={item.ref}>{item.label}</option>)}
                  </datalist>
                  <button onClick={createResourceBinding} disabled={busy}>挂载能力</button>
                  <button onClick={inferSelectedResources} disabled={busy}
                    title="读取节点配置里的 model_ref / agent_ref / tool_refs 并生成资源绑定">按配置补全</button>
                </div>}
                {resources.length === 0 && <p className="muted">
                  当前没有登记任何能力资源；工具/Agent 需设置 FLOWSTUDIO_CAPABILITY_TOOLS / FLOWSTUDIO_CAPABILITY_AGENTS。
                </p>}
              </div>}
            </>}
            {inspectorTab === 'io' && <div className="workflow-io-tab">
              <p className="muted">输入端口：{nodePorts(selectedNode).inputs.map((port) => port.port).join('、') || '无'}
                ；输出端口：{nodePorts(selectedNode).outputs.map((port) => port.port).join('、') || '无'}</p>
              {editable && !selectedLocked && (selectedNode.inputs ?? []).length > 0 && <div className="workflow-fields">
                {(selectedNode.inputs ?? []).map((port) => <Field key={port.port} label={'输入字段 · ' + port.port}>
                  <input key={selectedNode.node_id + ':' + port.port}
                    defaultValue={fieldSpecText(port)}
                    placeholder="逗号分隔；可写 名称:类型"
                    onBlur={(event) => updateInputFields(selectedNode.node_id, port.port, event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter') updateInputFields(selectedNode.node_id, port.port, event.currentTarget.value);
                    }} />
                </Field>)}
              </div>}
              {editable && !selectedLocked && (selectedNode.outputs ?? []).length > 0 && <div className="workflow-fields">
                {(selectedNode.outputs ?? []).map((port) => <Field key={port.port} label={'输出字段 · ' + port.port}>
                  <input key={'out-' + selectedNode.node_id + ':' + port.port}
                    defaultValue={fieldSpecText(port)}
                    placeholder="逗号分隔；可写 名称:类型"
                    onBlur={(event) => updateOutputFields(selectedNode.node_id, port.port, event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter') updateOutputFields(selectedNode.node_id, port.port, event.currentTarget.value);
                    }} />
                </Field>)}
              </div>}
              {editable && !selectedLocked && <p className="muted">字段类型可选，取值：{FIELD_TYPES.join('、')}；
                上下游都写了类型才会比对是否相容。</p>}
              {selectedBindings.length > 0 && <div className="workflow-bindings">
                <h3>数据绑定</h3>
                <ul>{selectedBindings.map((binding) => <li key={binding.binding_id}>
                  <code>{binding.binding_id}</code>
                  <span>{describeBindingSource(binding.source)} → {binding.target.node_id}.{binding.target.field}</span>
                  {editable && !selectedLocked && <button className="link"
                    onClick={() => deleteDataBinding(binding.binding_id)}>移除</button>}
                </li>)}</ul>
              </div>}
              {editable && !selectedLocked && (selectedNode.inputs ?? []).length > 0 && <div className="workflow-bindings">
                <h3>新增数据绑定</h3>
                <div className="workflow-fields">
                  <Field label="来源">
                    <select value={bindingKind ?? 'node_output'}
                      onChange={(event) => setBindingKind(event.target.value as DataBinding['source']['kind'])}>
                      <option value="node_output">上游节点输出</option>
                      <option value="workflow_input">全局输入</option>
                      <option value="constant">常量</option>
                      <option value="spec_field">规格字段</option>
                    </select>
                  </Field>
                  {(bindingKind ?? 'node_output') === 'node_output' && <>
                    <Field label="上游节点">
                      <select value={bindingSourceNode} onChange={(event) => setBindingSourceNode(event.target.value)}>
                        <option value="">选择节点</option>
                        {(scope?.nodes ?? []).filter((item) => item.node_id !== selectedNode.node_id)
                          .map((item) => <option key={item.node_id} value={item.node_id}>{item.node_id} · {item.name}</option>)}
                      </select>
                    </Field>
                    <Field label="产出字段">
                      <input value={bindingSourceField} maxLength={120}
                        placeholder="上游 outputs[].fields 中的字段"
                        onChange={(event) => setBindingSourceField(event.target.value)} />
                    </Field>
                  </>}
                  {(bindingKind ?? 'node_output') === 'workflow_input' && <Field label="全局输入">
                    <select value={bindingInput} onChange={(event) => setBindingInput(event.target.value)}>
                      <option value="">选择输入</option>
                      {(definition?.inputs ?? []).map((item) => <option key={item.id} value={item.id}>{item.name}（{item.id}）</option>)}
                    </select>
                  </Field>}
                  {(bindingKind ?? 'node_output') === 'constant' && <Field label="常量值">
                    <input value={bindingConstant} maxLength={500}
                      onChange={(event) => setBindingConstant(event.target.value)} />
                  </Field>}
                  {(bindingKind ?? 'node_output') === 'spec_field' && <Field label="规格路径">
                    <input value={bindingPointer} maxLength={200} placeholder="/requirements/0/goal"
                      onChange={(event) => setBindingPointer(event.target.value)} />
                  </Field>}
                  <Field label="目标输入字段">
                    <input value={bindingTarget} maxLength={120}
                      placeholder="本节点 inputs[].fields 中的字段"
                      onChange={(event) => setBindingTarget(event.target.value)} />
                  </Field>
                  <button onClick={createDataBinding} disabled={busy}>添加绑定</button>
                </div>
              </div>}
              {(selectedNode.inputs ?? []).length === 0 && (selectedNode.outputs ?? []).length === 0
                && <p className="muted">该节点没有端口声明。</p>}
            </div>}
            {inspectorTab === 'policy' && <ExecutionPolicyTab
              node={selectedNode} editable={editable && !selectedLocked} busy={busy}
              onTimeout={(value) => updateExecutionPolicy(selectedNode.node_id, { timeout_s: value })}
              onRetry={(value) => updateExecutionPolicy(selectedNode.node_id, { retry: value })}
              onBudget={(value) => updateExecutionPolicy(selectedNode.node_id, { budget_tokens: value })}
              onPermission={(value) => updateExecutionPolicy(selectedNode.node_id, { permission: value })}
              onAcceptance={(value) => updateAcceptanceCriteria(selectedNode.node_id, value)} />}
            {selectedErrors.length > 0 && <Issues issues={selectedErrors} />}
            {selectedWarnings.length > 0 && <Issues issues={selectedWarnings} warning />}
          </section> : <section className="panel workflow-summary" aria-label="工作流概览">
            <h2>概览</h2>
            <p className="muted">点击画布节点查看配置；双击模块节点进入子工作流。</p>
            <dl className="workflow-facts">
              <div><dt>节点</dt><dd>{scope?.nodes.length ?? 0}</dd></div>
              <div><dt>连线</dt><dd>{scope?.edges.length ?? 0}</dd></div>
              <div><dt>数据绑定</dt><dd>{scope?.bindings.length ?? 0}</dd></div>
              <div><dt>结构</dt><dd>{readiness?.structure_valid ? '通过' : '未通过'}</dd></div>
              <div><dt>配置</dt><dd>{readiness?.config_complete ? '完整' : '未完整'}</dd></div>
              <div><dt>执行</dt><dd>{readiness?.execution_ready ? '就绪' : '未接线'}</dd></div>
            </dl>
          </section>}

          {errors.length > 0 && <Issues issues={errors} focus={(index) => locate(errors[index])} />}
          {warnings.length > 0 && <Issues issues={warnings} warning focus={(index) => locate(warnings[index])} />}

          <section className="panel workflow-freeze" aria-label="冻结与版本">
            <div className="panel-title"><div><h2>冻结版本</h2>
              <span className="muted">只读快照，附带校验报告</span></div></div>
            {!version && !planPreview && <div className="workflow-freeze-row">
              <input aria-label="版本名称" placeholder="版本名称（可选）" maxLength={80} value={versionName}
                onChange={(event) => setVersionName(event.target.value)} />
              <button className="primary" onClick={() => void freezeDraft()}
                disabled={busy || !readiness?.config_complete}>冻结当前草稿</button>
            </div>}
            {versions.length === 0 && <p className="muted">尚无冻结版本。</p>}
            {versions.length > 0 && <ul className="workflow-versions">
              {versions.map((item) => <li key={item.id}>
                <button className="link" onClick={() => void openVersion(item.id)}>
                  v{item.revision}{item.name ? ' · ' + item.name : ''}
                </button>
                <span className="muted">{new Date(item.created_at).toLocaleString('zh-CN')}</span>
                <button className="link" disabled={busy || !draft} onClick={() => void restoreVersion(item.id)}>
                  恢复为草稿
                </button>
              </li>)}
            </ul>}
          </section>

          {version && <section className="panel workflow-freeze" aria-label="执行交接">
            <div className="panel-title"><div><h2>执行交接</h2>
              <span className="muted">把冻结版本交给第三部分，本页不执行任务</span></div></div>
            <p className="muted">
              执行器：{executor?.available ? '已配置' : '未配置'}
              {executor?.available ? '（' + (executor.node_types.join('、') || '未声明节点类型') + '）' : ''}
              ；版本：{version.validation_report.readiness.execution_ready ? '可执行' : '未就绪'}
            </p>
            {(version.definition.inputs ?? []).length > 0 && <div className="workflow-fields">
              {(version.definition.inputs ?? []).map((input) => <Field key={input.id}
                label={'输入 · ' + input.name + (input.required ? ' *' : '')}>
                <input value={executionInputs[input.id] ?? ''}
                  placeholder="JSON 或纯文本；纯文本按字符串传"
                  onChange={(event) => setExecutionInputs((current) => ({
                    ...current, [input.id]: event.target.value,
                  }))} />
              </Field>)}
            </div>}
            <div className="workflow-freeze-row">
              <button className="primary" onClick={() => void handOff()}
                disabled={busy || !version.validation_report.readiness.execution_ready || !executor?.available}>
                交接执行
              </button>
              <button className="link" disabled={busy} onClick={() => void (async () => {
                try {
                  const page = await api.executionHistory(version.id);
                  setExecutions(page.items);
                } catch (failure) {
                  fail(failure);
                }
              })()}>刷新历史</button>
            </div>
            {!version.validation_report.readiness.execution_ready && <p className="muted">
              交接要求版本可执行：需要第三部分注册执行器，并给 declared 节点挂载能力。
            </p>}
            {receipt && <p className="muted">
              最近回执：{receipt.status}{receipt.run_id ? ' · run_id ' + receipt.run_id : ''}
              {receipt.reason ? ' · ' + receipt.reason : ''}
            </p>}
            {executions.length === 0
              ? <p className="muted">尚无交接记录。</p>
              : <ul className="workflow-versions">{executions.map((item) => <li key={item.id}>
                <code>{item.status}</code>
                <span className="muted">{item.run_id ?? item.id}</span>
                <span className="muted">{new Date(item.created_at).toLocaleString('zh-CN')}</span>
              </li>)}</ul>}
          </section>}
        </aside>
      </div>
    </>}
  </section>;
}

/** 数据绑定的来源描述，供输入输出页签展示「上游变量」。 */
function describeBindingSource(source: DataBinding['source']): string {
  if (source.kind === 'node_output') return source.node_id + '.' + source.field;
  if (source.kind === 'spec_field') return '规格 ' + source.pointer;
  if (source.kind === 'workflow_input') return '工作流输入 ' + source.input_id;
  if ('value' in source) return '常量 ' + source.value;
  return '未知来源';
}

/** 端口字段的展示格式：名称，或 名称:类型。 */
function fieldSpecText(port: { fields?: string[]; field_types?: Record<string, string> }): string {
  const types = port.field_types ?? {};
  return (port.fields ?? []).map((name) => (types[name] ? name + ':' + types[name] : name)).join(', ');
}

/**
 * 执行策略页签：超时、重试、预算、权限与验收条件。
 *
 * 数值输入统一在失焦时提交，避免每敲一个数字就产生一条历史记录；
 * 权限与验收条件是列表，用换行分隔。
 */
function ExecutionPolicyTab({ node, editable, busy, onTimeout, onRetry, onBudget, onPermission, onAcceptance }: {
  node: WorkflowNode;
  editable: boolean;
  busy: boolean;
  onTimeout(value: number | null): void;
  onRetry(value: number): void;
  onBudget(value: number | null): void;
  onPermission(value: string[]): void;
  onAcceptance(value: string[]): void;
}) {
  const policy = executionPolicyOf(node);
  const config = (node.config ?? {}) as Record<string, unknown>;
  const criteria = Array.isArray(config.acceptance_criteria)
    ? (config.acceptance_criteria as string[]) : [];
  return <div className="workflow-policy-tab">
    <Field label="超时（秒）">
      <input type="number" min={0} step={1} disabled={!editable || busy}
        value={policy.timeout_s ?? ''}
        placeholder="不限制"
        onChange={(event) => {
          const raw = event.target.value;
          onTimeout(raw === '' ? null : Number(raw));
        }} />
    </Field>
    <Field label="重试次数（0–5）">
      <input type="number" min={0} max={5} step={1} disabled={!editable || busy}
        value={policy.retry ?? 0}
        onChange={(event) => {
          const raw = event.target.value;
          onRetry(raw === '' ? 0 : Number(raw));
        }} />
    </Field>
    <Field label="Token 预算">
      <input type="number" min={0} step={1} disabled={!editable || busy}
        value={policy.budget_tokens ?? ''}
        placeholder="不限制"
        onChange={(event) => {
          const raw = event.target.value;
          onBudget(raw === '' ? null : Number(raw));
        }} />
    </Field>
    <Field label="权限（每行一项）">
      <textarea rows={3} disabled={!editable || busy}
        defaultValue={(policy.permission ?? []).join('\n')}
        placeholder={'例如：' + EXECUTION_PERMISSIONS[0]}
        onBlur={(event) => onPermission(event.target.value.split('\n').map((item) => item.trim()).filter(Boolean))} />
    </Field>
    <p className="muted">可用权限作用域：{EXECUTION_PERMISSIONS.join('、')}</p>
    <Field label="验收条件（每行一项）">
      <textarea rows={3} disabled={!editable || busy}
        defaultValue={criteria.join('\n')}
        placeholder="每行一条可判定的验收标准"
        onBlur={(event) => onAcceptance(event.target.value.split('\n').map((item) => item.trim()).filter(Boolean))} />
    </Field>
    {!editable && <p className="muted">只读：冻结版本与草案预览不可编辑执行策略。</p>}
  </div>;
}

type SchemaField = { key: string; schema: Record<string, unknown>; required: boolean };

function schemaFields(spec: { config_schema?: unknown } | undefined): SchemaField[] {
  const properties = ((spec?.config_schema ?? {}) as { properties?: Record<string, unknown> }).properties;
  const required = ((spec?.config_schema ?? {}) as { required?: string[] }).required ?? [];
  if (!properties) return [];
  return Object.entries(properties).map(([key, value]) => ({
    key,
    schema: (value ?? {}) as Record<string, unknown>,
    required: required.includes(key),
  }));
}

function configDefault(schema: Record<string, unknown>): unknown {
  if (schema.type === 'array') return [];
  if (schema.type === 'number' || schema.type === 'integer') return null;
  if (schema.type === 'boolean') return false;
  if (schema.type === 'object') return {};
  if (schema.type === 'string') return '';
  return null;
}

/** 按 NodeSpec.config_schema 渲染单项配置；对象数组用列表编辑器，其余复杂字段退回 JSON 文本域。 */
function ConfigInput({ name, schema, value, onChange }: {
  name: string;
  schema: Record<string, unknown>;
  value: unknown;
  onChange(next: unknown): void;
}) {
  const type = String(schema.type ?? '');
  const options = Array.isArray(schema.enum) ? schema.enum.map(String) : null;
  const items = (schema.items ?? {}) as Record<string, unknown>;
  const [json, setJson] = useState(() => JSON.stringify(value ?? null, null, 2));
  useEffect(() => { setJson(JSON.stringify(value ?? null, null, 2)); }, [value]);

  if (options) {
    return <select value={String(value ?? '')} onChange={(event) => onChange(event.target.value)}>
      {!options.includes(String(value ?? '')) && <option value="">未设置</option>}
      {options.map((option) => <option key={option} value={option}>{option}</option>)}
    </select>;
  }
  if (type === 'number' || type === 'integer') {
    return <input type="number" value={typeof value === 'number' ? value : ''}
      onChange={(event) => onChange(event.target.value === '' ? null : Number(event.target.value))} />;
  }
  if (type === 'string') {
    const long = /prompt|instruction|expression|summary|description|text/i.test(name);
    return long
      ? <textarea rows={3} value={String(value ?? '')} onChange={(event) => onChange(event.target.value)} />
      : <input value={String(value ?? '')} onChange={(event) => onChange(event.target.value)} />;
  }
  if (type === 'array' && ['string', 'number', 'integer'].includes(String(items.type ?? ''))) {
    const text = Array.isArray(value) ? value.join('\n') : '';
    return <textarea rows={2} value={text} onChange={(event) => onChange(
      event.target.value.split('\n').map((item) => item.trim()).filter(Boolean),
    )} />;
  }
  if (type === 'array' && String(items.type ?? 'object') === 'object') {
    const rows = (Array.isArray(value) ? value : []) as Record<string, unknown>[];
    const fields = schemaFields({
      config_schema: { properties: items.properties ?? {}, required: items.required ?? [] },
    });
    const replace = (next: Record<string, unknown>[]) => onChange(next);
    return <div className="config-list">
      {rows.map((row, index) => <div className="config-list-item" key={index}>
        {fields.map((field) => <label key={field.key}>
          <span>{field.key}{field.required ? ' *' : ''}</span>
          <ConfigInput name={field.key} schema={field.schema} value={row[field.key]}
            onChange={(next) => replace(rows.map((item, i) => (
              i === index ? { ...item, [field.key]: next } : item
            )))} />
        </label>)}
        <button type="button" className="link"
          onClick={() => replace(rows.filter((_, i) => i !== index))}>移除</button>
      </div>)}
      <button type="button" className="link" onClick={() => replace([...rows, Object.fromEntries(
        fields.map((field) => [field.key, configDefault(field.schema)]),
      )])}>添加一项</button>
    </div>;
  }
  return <textarea rows={3} value={json}
    onChange={(event) => setJson(event.target.value)}
    onBlur={() => {
      try { onChange(json.trim() ? JSON.parse(json) : null); }
      catch { /* 非法 JSON 保持原值，保存时服务端仍会拦下来 */ }
    }} />;
}
