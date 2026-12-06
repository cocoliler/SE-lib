import type {
  ApplyWorkflowPlanRequest, CreatePlanningRunRequest, CreateWorkflowDraftRequest, CreateWorkflowPlanRequest,
  ErrorEnvelope, ExecutionReceipt, ExecutionReceiptPage, ExecutionRequest,
  ExecutorRegistryDocument, FreezeWorkflowRequest,
  ImportWorkflowRequest, Layout, LayoutWriteRequest, NodeRegistryDocument, OrchestrationRequest,
  PlanDerivation, PlanRevision, PlanRevisionSummaryPage, PlanningRun, PlanningRunCreated,
  PlanningRunTasksResponse, Project, ProjectPage, RestoreWorkflowRequest, SavePlanRequest,
  SavePlanResponse, SavePlanRevisionRequest, SpecRevision, SpecRevisionPage,
  SpecRevisionWriteRequest, SuggestWorkflowPatchRequest, WorkflowDefinitionValidationRequest, WorkflowDraft,
  WorkflowDraftPage, WorkflowDraftWriteRequest, WorkflowExportBundle, WorkflowPatch, WorkflowPatchPreview,
  WorkflowPlanPreview, WorkflowValidationReport,
  WorkflowLayout, WorkflowLayoutWriteRequest,
  WorkflowVersion, WorkflowVersionSummaryPage,
} from './generated/contracts';

export class ApiFailure extends Error {
  constructor(readonly detail: ErrorEnvelope['error']) {
    super(detail.message);
  }
}

export function backendApi(signal: AbortSignal) {
  // A retry after a lost response must reuse the original command key.
  const keys = new Map<string, string>();

  async function request<T>(path: string, method = 'GET', data?: unknown, timeout = 15000): Promise<T> {
    const body = data === undefined ? undefined : JSON.stringify(data);
    const headers: Record<string, string> = { Accept: 'application/json' };
    const command = method + ' ' + path + '\n' + body;
    if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
      const key = keys.get(command) ?? crypto.randomUUID();
      keys.set(command, key);
      headers['Idempotency-Key'] = key;
    }
    const response = await fetch('/api/v1' + path, {
      method, body, headers, signal: AbortSignal.any([signal, AbortSignal.timeout(timeout)]),
    });
    const json = response.headers.get('content-type')?.includes('application/json')
      ? await response.json() : null;
    if (!response.ok || json === null) {
      if (response.status < 500 || json?.error) keys.delete(command);
      if (json?.error) throw new ApiFailure(json.error);
      throw new Error('无法读取后端响应（HTTP ' + response.status + '），请检查服务是否已启动。');
    }
    keys.delete(command);
    return json as T;
  }

  return {
    projects: (cursor?: string) => request<ProjectPage>('/projects' + page(cursor)),
    createProject: (name: string) => request<Project>('/projects', 'POST', { name }),
    specs: (id: string) => request<SpecRevisionPage>('/projects/' + id + '/spec-revisions?limit=1'),
    saveSpec: (id: string, data: SpecRevisionWriteRequest) =>
      request<SpecRevision>('/projects/' + id + '/spec-revisions', 'POST', data),
    startRun: (data: CreatePlanningRunRequest) => request<PlanningRunCreated>('/planning-runs', 'POST', data),
    run: (id: string) => request<PlanningRun>('/planning-runs/' + id),
    tasks: (id: string) => request<PlanningRunTasksResponse>('/planning-runs/' + id + '/tasks'),
    orchestrate: (data: OrchestrationRequest) => request<PlanDerivation>('/orchestrations', 'POST', data),
    createPlan: (id: string, data: SavePlanRequest) =>
      request<SavePlanResponse>('/projects/' + id + '/plans', 'POST', data),
    appendPlan: (id: string, data: SavePlanRevisionRequest) =>
      request<PlanRevision>('/plans/' + id + '/revisions', 'POST', data),
    history: (id: string, cursor?: string) => request<PlanRevisionSummaryPage>('/plans/' + id + '/revisions' + page(cursor)),
    revision: (id: string) => request<PlanRevision>('/plan-revisions/' + id),
    layout: (id: string) => request<Layout>('/plan-revisions/' + id + '/layout'),
    saveLayout: (id: string, data: LayoutWriteRequest) =>
      request<Layout>('/plan-revisions/' + id + '/layout', 'PUT', data),
    nodeRegistry: () => request<NodeRegistryDocument>('/node-registry'),
    createWorkflow: (projectId: string, data: CreateWorkflowDraftRequest) =>
      request<WorkflowDraft>('/projects/' + projectId + '/workflows', 'POST', data),
    listWorkflows: (projectId: string, cursor?: string) =>
      request<WorkflowDraftPage>('/projects/' + projectId + '/workflows' + page(cursor)),
    workflow: (id: string) => request<WorkflowDraft>('/workflows/' + id),
    saveWorkflow: (id: string, data: WorkflowDraftWriteRequest) =>
      request<WorkflowDraft>('/workflows/' + id, 'PUT', data),
    validateWorkflowDefinition: (data: WorkflowDefinitionValidationRequest) =>
      request<WorkflowValidationReport>('/workflow-definitions/validate', 'POST', data),
    freezeWorkflow: (id: string, data: FreezeWorkflowRequest) =>
      request<WorkflowVersion>('/workflows/' + id + '/versions', 'POST', data),
    workflowVersions: (id: string, cursor?: string) =>
      request<WorkflowVersionSummaryPage>('/workflows/' + id + '/versions' + page(cursor)),
    workflowVersion: (id: string) => request<WorkflowVersion>('/workflow-versions/' + id),
    exportWorkflow: (id: string) => request<WorkflowExportBundle>('/workflows/' + id + '/export'),
    importWorkflow: (projectId: string, data: ImportWorkflowRequest) =>
      request<WorkflowDraft>('/projects/' + projectId + '/workflows/import', 'POST', data),
    restoreWorkflow: (id: string, data: RestoreWorkflowRequest) =>
      request<WorkflowDraft>('/workflows/' + id + '/restore', 'POST', data),
    workflowLayout: (id: string) => request<WorkflowLayout>('/workflows/' + id + '/layout'),
    saveWorkflowLayout: (id: string, data: WorkflowLayoutWriteRequest) =>
      request<WorkflowLayout>('/workflows/' + id + '/layout', 'PUT', data),
    createWorkflowPlan: (projectId: string, data: CreateWorkflowPlanRequest) =>
      request<WorkflowPlanPreview>('/projects/' + projectId + '/workflow-plans', 'POST', data, 70000),
    previewWorkflowPlan: (projectId: string, data: { plan_revision_id?: string; draft: ApplyWorkflowPlanRequest['draft'] }) =>
      request<WorkflowPlanPreview>('/projects/' + projectId + '/workflow-plan-drafts/preview', 'POST', data),
    applyWorkflowPlan: (projectId: string, data: ApplyWorkflowPlanRequest) =>
      request<WorkflowDraft>('/projects/' + projectId + '/workflow-plan-drafts/apply', 'POST', data, 70000),
    suggestWorkflowPatch: (id: string, data: SuggestWorkflowPatchRequest) =>
      request<WorkflowPatch>('/workflows/' + id + '/patch/suggest', 'POST', data, 70000),
    previewWorkflowPatch: (id: string, data: WorkflowPatch) =>
      request<WorkflowPatchPreview>('/workflows/' + id + '/patch/preview', 'POST', data),
    applyWorkflowPatch: (id: string, data: WorkflowPatch) =>
      request<WorkflowDraft>('/workflows/' + id + '/patch', 'POST', data, 70000),
    executionCapabilities: () => request<ExecutorRegistryDocument>('/execution-capabilities'),
    createExecution: (data: ExecutionRequest) =>
      request<ExecutionReceipt>('/executions', 'POST', data),
    executionHistory: (versionId: string, cursor?: string) =>
      request<ExecutionReceiptPage>('/workflow-versions/' + versionId + '/executions' + page(cursor)),
  };
}

function page(cursor?: string) {
  return cursor ? '?cursor=' + encodeURIComponent(cursor) : '';
}
