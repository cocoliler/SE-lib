// 本文件由 tech/scripts/export_contracts.py 自动生成，请勿手改。
// 重新生成：python tech/scripts/export_contracts.py
export const SCHEMA_VERSION = "1.0";
export const RULES_VERSION = "1.0";

export type AddNodeOperation = {
  op?: "add_node";
  scope: string;
  node: StartNode | TaskNode | LLMNode | AgentNode | MultiAgentNode | ToolNode | KnowledgeRetrievalNode | CodeNode | HttpNode | ConditionNode | HumanNode | MergeNode | LoopNode | SubflowNode | EndNode;
};

export type AgentConfig = {
  agent_ref: string;
  model_ref?: string | null;
  instruction: string;
  tool_refs?: string[];
  max_iterations?: number;
  token_budget?: number | null;
  timeout_s?: number | null;
  permission_policy?: string[];
  expected_outputs?: string[];
};

export type AgentNode = {
  node_id: string;
  type?: "agent";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: AgentConfig;
};

export type ApiError = {
  code: ErrorCode;
  message: string;
  issues: Issue[];
  request_id: string;
};

export type ApplyWorkflowPlanRequest = {
  plan_revision_id: string;
  draft: WorkflowPlanDraft;
  name?: string | null;
  workflow_type?: WorkflowType;
};

export type AssumptionImpact = "low" | "critical";

export type BindOperation = {
  op?: "bind";
  scope: string;
  binding: DataBinding | ResourceBinding;
};

export type CanvasNote = {
  id: string;
  text: string;
  x: number;
  y: number;
  color?: string | null;
};

export type CapabilityRef = {
  ref: string;
  kind: "model" | "tool" | "agent" | "knowledge";
  label: string;
  metadata?: Record<string, unknown>;
};

export type CodeConfig = {
  language: "python" | "javascript";
  source: string;
  timeout_s?: number | null;
};

export type CodeNode = {
  node_id: string;
  type?: "code";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: CodeConfig;
};

export type ConditionConfig = {
  expression: string;
  label?: string | null;
};

export type ConditionNode = {
  node_id: string;
  type?: "condition";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: ConditionConfig;
};

export type ConnectOperation = {
  op?: "connect";
  scope: string;
  edge: ControlEdge;
};

export type ConstantSource = {
  kind?: "constant";
  value: string;
};

export type ControlEdge = {
  source_node_id: string;
  target_node_id: string;
  source_port: string;
  target_port: string;
};

export type Coverage = {
  covered_ids: string[];
  uncovered_ids: string[];
};

export type CreatePlanningRunRequest = {
  spec_revision_id: string;
  mode: PlanningMode;
  config: PlanningConfig;
  fixture_id?: string | null;
};

export type CreateProjectRequest = {
  name: string;
};

export type CreateWorkflowDraftRequest = {
  plan_revision_id: string;
  name?: string | null;
  workflow_type?: WorkflowType;
  max_inline_tasks?: number;
  max_module_tasks?: number;
};

export type CreateWorkflowPlanRequest = {
  plan_revision_id: string;
  mode?: WorkflowPlanMode;
  fixture_id?: string | null;
  instruction?: string | null;
  previous_draft?: WorkflowPlanDraft | null;
  feedback?: string | null;
  workflow_type?: WorkflowType;
  max_inline_tasks?: number;
  max_module_tasks?: number;
};

export type DataBinding = {
  binding_id: string;
  source: NodeOutputSource | SpecFieldSource | WorkflowInputSource | ConstantSource;
  target: DataTarget;
};

export type DataTarget = {
  node_id: string;
  field: string;
};

export type Deliverable = {
  id: string;
  text: string;
};

export type DesignSpecContent = {
  schema_version: "1.0";
  product_name: string;
  background: string;
  goals: string[];
  target_users: string[];
  requirements: Requirement[];
  technical_constraints: string[];
  development_constraints: string[];
  delivery_requirements: string[];
  acceptance_criteria: string[];
  supplemental_text: string;
  confirmed_assumptions: string[];
};

export type DisconnectOperation = {
  op?: "disconnect";
  scope: string;
  edge: ControlEdge;
};

export type EndConfig = {
  outputs?: WorkflowOutput[];
};

export type EndNode = {
  node_id: string;
  type?: "end";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: EndConfig;
};

export type ErrorCode = "VALIDATION_FAILED" | "NOT_FOUND" | "REVISION_CONFLICT" | "IDEMPOTENCY_CONFLICT" | "PAYLOAD_TOO_LARGE" | "QUEUE_FULL" | "STORAGE_BUSY" | "RESULT_NOT_READY" | "ORIGIN_FORBIDDEN" | "MODEL_FAILED" | "UNRESOLVED_REFERENCE";

export type ErrorEnvelope = {
  error: ApiError;
};

export type EstimatedEffort = {
  min_hours: number;
  max_hours: number;
  basis: string;
  is_estimate: true;
};

export type ExecutionBudget = {
  max_steps?: number;
  max_tokens?: number | null;
  timeout_s?: number | null;
};

export type ExecutionPolicy = {
  timeout_s?: number | null;
  retry?: number;
  permission?: string[];
  budget_tokens?: number | null;
};

export type ExecutionReceipt = {
  id: string;
  version_id: string;
  workflow_id: string;
  input_hash: string;
  status: HandoffStatus;
  run_id?: string | null;
  reason?: string | null;
  created_at: string;
};

export type ExecutionReceiptPage = {
  items: ExecutionReceipt[];
  next_cursor: string | null;
};

export type ExecutionRequest = {
  version_id: string;
  inputs?: Record<string, unknown>;
  budget?: ExecutionBudget;
  permissions?: string[];
  rationale?: string | null;
};

export type ExecutionStage = {
  stage_id: string;
  task_ids: string[];
};

export type ExecutionSupport = "builtin" | "declared" | "unsupported";

export type ExecutorRegistryDocument = {
  available: boolean;
  node_types: NodeType[];
  source: string;
};

export type ExpandNodeOperation = {
  op?: "expand_node";
  scope: string;
  node_id: string;
  module: WorkflowModule;
};

export type ExportBundle = {
  schema_version: "1.0";
  spec_snapshot: DesignSpecContent;
  policy_snapshot: PlanningPolicy | null;
  plan_revision: PlanRevision;
  layout: Layout | null;
};

export type FreezeWorkflowRequest = {
  expected_revision: number;
  name?: string | null;
};

export type Granularity = "coarse" | "standard" | "fine";

export type HandoffStatus = "ACCEPTED" | "REJECTED";

export type HttpConfig = {
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  url: string;
  headers?: Record<string, string>;
  body_template?: string | null;
  timeout_s?: number | null;
};

export type HttpNode = {
  node_id: string;
  type?: "http";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: HttpConfig;
};

export type HumanConfig = {
  prompt: string;
  options?: string[];
};

export type HumanNode = {
  node_id: string;
  type?: "human";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: HumanConfig;
};

export type ImportWorkflowRequest = {
  definition: WorkflowDefinition;
  validation_report?: WorkflowValidationReport | null;
  name?: string | null;
};

export type Issue = {
  code: IssueCode;
  severity: IssueSeverity;
  path: string;
  message: string;
  task_ids: string[];
  edges: TaskEdge[];
  suggestion: string;
};

export type IssueCode = "SPEC_REQUIRED" | "DUPLICATE_ID" | "MISSING_DEPENDENCY" | "SELF_DEPENDENCY" | "DUPLICATE_DEPENDENCY" | "CYCLE" | "INVALID_STAGE" | "INVALID_ROLE" | "INVALID_CATEGORY" | "STAGE_EDGE_FORBIDDEN" | "MISSING_INPUT" | "INPUT_NOT_DEPENDENCY" | "UNKNOWN_REQUIREMENT" | "REQUIRED_UNCOVERED" | "REQUIRED_CATEGORY" | "UNCONFIRMED_ASSUMPTION" | "CRITICAL_ASSUMPTION" | "POSSIBLE_DUPLICATE" | "ORPHAN" | "POLICY_UNSATISFIABLE" | "SOURCE_MISMATCH" | "UNKNOWN_NODE_TYPE" | "INVALID_NODE_CONFIG" | "EDGE_ENDPOINT_MISSING" | "EDGE_PORT_UNKNOWN" | "DUPLICATE_EDGE" | "SELF_EDGE" | "UNREACHABLE_NODE" | "DEAD_END_PATH" | "NODE_COUNT" | "INVALID_BINDING" | "INVALID_RESOURCE_BINDING" | "EXECUTOR_NOT_WIRED" | "EXECUTION_NOT_READY" | "MODULE_REF_MISSING" | "MODULE_NESTED" | "UNREFERENCED_MODULE" | "PLAN_MODE_UNSUPPORTED" | "PATCH_OPERATION_FAILED" | "PATCH_LOCKED_FIELD" | "BRANCH_MERGE_MISMATCH" | "TYPE_MISMATCH" | "INVALID_EXECUTION_POLICY" | "UNKNOWN_PERMISSION";

export type IssueSeverity = "error" | "warning";

export type KnowledgeRetrievalConfig = {
  knowledge_ref: string;
  query_template: string;
  top_k?: number;
  output_schema?: Record<string, unknown> | null;
  timeout_s?: number | null;
};

export type KnowledgeRetrievalNode = {
  node_id: string;
  type?: "knowledge_retrieval";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: KnowledgeRetrievalConfig;
};

export type LLMConfig = {
  model_ref: string;
  system_prompt?: string;
  prompt_template: string;
  output_schema?: Record<string, unknown> | null;
  generation_parameters?: Record<string, unknown>;
  timeout_s?: number | null;
};

export type LLMNode = {
  node_id: string;
  type?: "llm";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: LLMConfig;
};

export type Layout = {
  plan_revision_id: string;
  revision: number;
  positions: Record<string, Position>;
  notes: CanvasNote[];
  viewport: Viewport;
};

export type LayoutWriteRequest = {
  expected_revision: number;
  positions: Record<string, Position>;
  notes: CanvasNote[];
  viewport: Viewport;
};

export type LoopConfig = {
  module_id: string;
  mode?: LoopMode;
  iterations?: number;
  item_field?: string | null;
};

export type LoopMode = "times" | "for_each";

export type LoopNode = {
  node_id: string;
  type?: "loop";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: LoopConfig;
};

export type MergeConfig = {
  strategy: MergeStrategy;
};

export type MergeNode = {
  node_id: string;
  type?: "merge";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: MergeConfig;
};

export type MergeStrategy = "all" | "any" | "first_success";

export type MultiAgentConfig = {
  instruction: string;
  agent_refs: string[];
  coordinator_ref?: string | null;
  max_rounds?: number;
  token_budget?: number | null;
  expected_outputs?: string[];
};

export type MultiAgentNode = {
  node_id: string;
  type?: "multi_agent";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: MultiAgentConfig;
};

export type NodeOutputSource = {
  kind?: "node_output";
  node_id: string;
  field: string;
};

export type NodeRegistryDocument = {
  schema_version?: "1.0";
  nodes: NodeSpec[];
  resources?: CapabilityRef[];
};

export type NodeSpec = {
  type: NodeType;
  display_name: string;
  category: string;
  description: string;
  icon_key: string;
  config_schema: Record<string, unknown>;
  input_ports: string[];
  output_ports: string[];
  default_config?: Record<string, unknown>;
  validation_rules?: string[];
  execution_support: ExecutionSupport;
};

export type NodeType = "start" | "task" | "llm" | "agent" | "multi_agent" | "tool" | "knowledge_retrieval" | "code" | "http" | "condition" | "human" | "merge" | "loop" | "subflow" | "end";

export type OrchestrationRequest = {
  spec_revision_id: string;
  policy?: PlanningPolicy | null;
  tasks: Task[];
};

export type OriginMode = "REAL" | "TEST" | "NONE";

export type PatchLockedField = {
  scope: string;
  node_id: string;
  field: string;
};

export type PlanDerivation = {
  input_hash: string;
  edges: TaskEdge[];
  execution_stages: ExecutionStage[];
  parallel_batches: string[][];
  ordered_task_ids: string[];
  validation_report: ValidationReport;
};

export type PlanEdge = {
  source_node_id: string;
  target_node_id: string;
  source_port?: string | null;
  target_port?: string | null;
};

export type PlanModule = {
  module_id: string;
  name: string;
  stage: string;
  summary?: string;
  task_ids: string[];
};

export type PlanNode = {
  node_id: string;
  node_type: NodeType;
  name: string;
  purpose?: string;
  task_refs?: string[];
  requirement_refs?: string[];
  config?: Record<string, unknown> | null;
};

export type PlanRevision = {
  id: string;
  plan_id: string;
  revision: number;
  name?: string | null;
  spec_revision_id: string;
  planning_run_id: string | null;
  parent_revision_id: string | null;
  policy_snapshot: PlanningPolicy | null;
  source: PlanSource;
  origin_mode: OriginMode;
  confirmed_assumption_ids: string[];
  tasks: Task[];
  edges: TaskEdge[];
  execution_stages: ExecutionStage[];
  parallel_batches: string[][];
  ordered_task_ids: string[];
  validation_report: ValidationReport;
  hash: string;
  created_at: string;
};

export type PlanRevisionSummary = {
  id: string;
  plan_id: string;
  revision: number;
  name?: string | null;
  spec_revision_id: string;
  source: PlanSource;
  origin_mode: OriginMode;
  hash: string;
  created_at: string;
};

export type PlanRevisionSummaryPage = {
  items: PlanRevisionSummary[];
  next_cursor: string | null;
};

export type PlanSource = "AI" | "TEST" | "MANUAL";

export type PlanningConfig = {
  model: string;
  granularity: Granularity;
  planning_constraints: string[];
  policy?: PlanningPolicy | null;
};

export type PlanningMode = "REAL" | "TEST";

export type PlanningPolicy = {
  schema_version: "1.0";
  rules_version: "1.0";
  allowed_stages: string[] | null;
  allowed_roles: string[] | null;
  allowed_categories: string[] | null;
  allowed_stage_edges: StageEdge[] | null;
  required_categories: string[];
};

export type PlanningRun = {
  id: string;
  spec_revision_id: string;
  mode: PlanningMode;
  status: PlanningStatus;
  config_snapshot: PlanningConfig;
  attempt_count: number;
  fixture_id?: string | null;
  usage?: TokenUsage | null;
  error?: RunError | null;
  proposal?: TaskProposal | null;
  validation_report?: ValidationReport | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
};

export type PlanningRunCreated = {
  id: string;
  status: "QUEUED";
  poll_url: string;
};

export type PlanningRunTasksResponse = {
  tasks: Task[];
};

export type PlanningStatus = "QUEUED" | "RUNNING" | "SUCCEEDED" | "NEEDS_INPUT" | "FAILED";

export type Port = {
  port: string;
  fields?: string[];
  field_types?: Record<string, string>;
};

export type Position = {
  x: number;
  y: number;
};

export type PreviewWorkflowPlanRequest = {
  plan_revision_id?: string | null;
  workflow_type?: WorkflowType;
  draft: WorkflowPlanDraft;
};

export type Project = {
  id: string;
  name: string;
  archived_at: string | null;
  created_at: string;
};

export type ProjectPage = {
  items: Project[];
  next_cursor: string | null;
};

export type RemoveNodeOperation = {
  op?: "remove_node";
  scope: string;
  node_id: string;
  edges?: ControlEdge[];
  bindings?: string[];
};

export type RenameNodeOperation = {
  op?: "rename_node";
  scope: string;
  node_id: string;
  name: string;
};

export type ReplaceNodeOperation = {
  op?: "replace_node";
  scope: string;
  node_id: string;
  node_type: NodeType;
  config?: Record<string, unknown> | null;
};

export type Requirement = {
  id: string;
  kind: RequirementKind;
  text: string;
  priority: RequirementPriority;
  acceptance_criteria: string[];
};

export type RequirementKind = "functional" | "nonfunctional";

export type RequirementPriority = "must" | "should" | "could";

export type ResourceBinding = {
  binding_id: string;
  node_id: string;
  kind: "model" | "tool" | "agent" | "knowledge";
  ref: string;
};

export type RestoreWorkflowRequest = {
  version_id: string;
  expected_revision: number;
};

export type RunError = {
  code: RunFailureCode;
  message: string;
  provider_request_id?: string | null;
  retryable: boolean;
};

export type RunFailureCode = "MODEL_SCHEMA" | "MODEL_EMPTY" | "MODEL_TRUNCATED" | "MODEL_BUDGET" | "MODEL_TIMEOUT" | "MODEL_AUTH" | "MODEL_RATE_LIMITED" | "MODEL_NETWORK" | "PROCESS_INTERRUPTED" | "POLICY_UNSATISFIABLE" | "INTERNAL_ERROR";

export type SavePlanRequest = {
  spec_revision_id: string;
  name?: string | null;
  planning_run_id?: string | null;
  policy?: PlanningPolicy | null;
  tasks: Task[];
  confirmed_assumption_ids: string[];
  layout?: Layout | null;
};

export type SavePlanResponse = {
  plan_id: string;
  revision: PlanRevision;
};

export type SavePlanRevisionRequest = {
  spec_revision_id: string;
  name?: string | null;
  planning_run_id?: string | null;
  policy?: PlanningPolicy | null;
  tasks: Task[];
  confirmed_assumption_ids: string[];
  layout?: Layout | null;
  expected_revision: number;
  parent_revision_id?: string | null;
};

export type SpecFieldSource = {
  kind?: "spec_field";
  pointer: string;
};

export type SpecInput = {
  kind: "spec";
  requirement_id: string;
};

export type SpecRevision = {
  id: string;
  spec_id: string;
  revision: number;
  content: DesignSpecContent;
  hash: string;
  created_at: string;
};

export type SpecRevisionPage = {
  items: SpecRevision[];
  next_cursor: string | null;
};

export type SpecRevisionWriteRequest = {
  expected_revision: number;
  content: DesignSpecContent;
};

export type SpecValidationRequest = {
  content: DesignSpecContent;
};

export type StageEdge = {
  from: string;
  to: string;
};

export type StartConfig = {
  inputs?: WorkflowInput[];
};

export type StartNode = {
  node_id: string;
  type?: "start";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: StartConfig;
};

export type SubflowConfig = {
  module_id: string;
  name: string;
  summary?: string;
  task_count?: number;
};

export type SubflowNode = {
  node_id: string;
  type?: "subflow";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: SubflowConfig;
};

export type SuggestWorkflowPatchRequest = {
  instruction: string;
};

export type Task = {
  task_id: string;
  name: string;
  description: string;
  category: string;
  stage: string;
  priority: TaskPriority;
  assigned_role: string;
  dependencies: string[];
  inputs: (SpecInput | TaskInput)[];
  deliverables: Deliverable[];
  acceptance_criteria: string[];
  source_requirement_ids: string[];
  rationale: string;
  assumptions: TaskAssumption[];
  estimated_effort: EstimatedEffort | null;
};

export type TaskAssumption = {
  id: string;
  text: string;
  impact: AssumptionImpact;
};

export type TaskConfig = {
  description: string;
  assigned_role: string;
  priority: TaskPriority;
  deliverables: Deliverable[];
  acceptance_criteria: string[];
};

export type TaskEdge = {
  source: string;
  target: string;
};

export type TaskInput = {
  kind: "task";
  task_id: string;
  deliverable_id: string;
};

export type TaskNode = {
  node_id: string;
  type?: "task";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: TaskConfig;
};

export type TaskPriority = "high" | "medium" | "low";

export type TaskProposal = {
  schema_version: "1.0";
  tasks: Task[];
  blocking_questions: string[];
};

export type TokenUsage = {
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  total_tokens?: number | null;
};

export type ToolConfig = {
  tool_ref: string;
  argument_bindings?: Record<string, unknown>;
  output_schema?: Record<string, unknown> | null;
  timeout_s?: number | null;
  retry_policy?: Record<string, unknown> | null;
};

export type ToolNode = {
  node_id: string;
  type?: "tool";
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  execution_policy?: ExecutionPolicy;
  locked?: boolean;
  locked_fields?: string[];
  config: ToolConfig;
};

export type UnbindOperation = {
  op?: "unbind";
  scope: string;
  binding_kind: "data" | "resource";
  binding_id: string;
};

export type UpdateNodeOperation = {
  op?: "update_node";
  scope: string;
  node_id: string;
  name?: string | null;
  config?: Record<string, unknown> | null;
};

export type ValidationReport = {
  valid: boolean;
  errors: Issue[];
  warnings: Issue[];
  coverage: Coverage;
  rules_version: "1.0";
  input_hash: string;
};

export type Viewport = {
  x: number;
  y: number;
  zoom: number;
};

export type WorkflowDefinition = {
  workflow_id: string;
  schema_version?: "1.0";
  project_id?: string | null;
  spec_revision_id?: string | null;
  plan_revision_id?: string | null;
  workflow_type: WorkflowType;
  nodes: (StartNode | TaskNode | LLMNode | AgentNode | MultiAgentNode | ToolNode | KnowledgeRetrievalNode | CodeNode | HttpNode | ConditionNode | HumanNode | MergeNode | LoopNode | SubflowNode | EndNode)[];
  edges: ControlEdge[];
  data_bindings?: DataBinding[];
  resource_bindings?: ResourceBinding[];
  modules?: WorkflowModule[];
  inputs?: WorkflowInput[];
  outputs?: WorkflowOutput[];
  execution_policy?: Record<string, unknown>;
  revision?: number;
};

export type WorkflowDefinitionValidationRequest = {
  definition: WorkflowDefinition;
  requirement_ids?: string[];
};

export type WorkflowDraft = {
  id: string;
  project_id: string;
  revision: number;
  workflow_type: WorkflowType;
  spec_revision_id?: string | null;
  plan_revision_id?: string | null;
  name?: string | null;
  definition: WorkflowDefinition;
  validation_report: WorkflowValidationReport;
  input_hash: string;
  created_at: string;
  updated_at: string;
};

export type WorkflowDraftPage = {
  items: WorkflowDraftSummary[];
  next_cursor: string | null;
};

export type WorkflowDraftSummary = {
  id: string;
  project_id: string;
  revision: number;
  workflow_type: WorkflowType;
  spec_revision_id?: string | null;
  plan_revision_id?: string | null;
  name?: string | null;
  created_at: string;
  updated_at: string;
};

export type WorkflowDraftWriteRequest = {
  expected_revision: number;
  definition: WorkflowDefinition;
};

export type WorkflowExportBundle = {
  schema_version?: "1.0";
  definition: WorkflowDefinition;
  validation_report: WorkflowValidationReport;
};

export type WorkflowInput = {
  id: string;
  name: string;
  kind: "spec_revision" | "parameter";
  required?: boolean;
};

export type WorkflowInputSource = {
  kind?: "workflow_input";
  input_id: string;
};

export type WorkflowLayout = {
  workflow_id: string;
  revision: number;
  positions: Record<string, Position>;
  viewport: Viewport;
};

export type WorkflowLayoutWriteRequest = {
  expected_revision: number;
  positions: Record<string, Position>;
  viewport: Viewport;
};

export type WorkflowModule = {
  module_id: string;
  name: string;
  summary?: string;
  nodes: (StartNode | TaskNode | LLMNode | AgentNode | MultiAgentNode | ToolNode | KnowledgeRetrievalNode | CodeNode | HttpNode | ConditionNode | HumanNode | MergeNode | LoopNode | SubflowNode | EndNode)[];
  edges: ControlEdge[];
  data_bindings?: DataBinding[];
  resource_bindings?: ResourceBinding[];
  task_refs?: string[];
};

export type WorkflowOutput = {
  id: string;
  name: string;
  source_node_id: string;
  source_field: string;
};

export type WorkflowPatch = {
  workflow_id: string;
  expected_revision: number;
  operations: (AddNodeOperation | UpdateNodeOperation | RenameNodeOperation | RemoveNodeOperation | ReplaceNodeOperation | ExpandNodeOperation | ConnectOperation | DisconnectOperation | BindOperation | UnbindOperation)[];
  rationale?: string | null;
  locked_fields?: PatchLockedField[];
};

export type WorkflowPatchPreview = {
  workflow_id: string;
  before: WorkflowPatchSummary;
  after: WorkflowPatchSummary;
  issues_added: Issue[];
  issues_removed: Issue[];
};

export type WorkflowPatchSummary = {
  node_count: number;
  edge_count: number;
  module_count: number;
  data_binding_count: number;
  resource_binding_count: number;
  error_count: number;
  warning_count: number;
};

export type WorkflowPlanDraft = {
  title: string;
  rationale?: string;
  inputs?: WorkflowInput[];
  nodes: PlanNode[];
  edges?: PlanEdge[];
  data_bindings?: DataBinding[];
  declared_outputs?: Record<string, string[]>;
  module_plan?: PlanModule[];
};

export type WorkflowPlanMode = "deterministic" | "test" | "real";

export type WorkflowPlanPreview = {
  draft: WorkflowPlanDraft;
  definition: WorkflowDefinition;
  validation_report: WorkflowValidationReport;
};

export type WorkflowReadiness = {
  structure_valid: boolean;
  config_complete: boolean;
  execution_ready: boolean;
};

export type WorkflowType = "software_development" | "application_runtime";

export type WorkflowValidationReport = {
  valid: boolean;
  errors: Issue[];
  warnings: Issue[];
  readiness: WorkflowReadiness;
  coverage: Coverage;
  rules_version: "1.0";
  input_hash: string;
};

export type WorkflowValidationRequest = {
  spec_revision_id: string;
  policy?: PlanningPolicy | null;
  tasks: Task[];
};

export type WorkflowVersion = {
  id: string;
  workflow_id: string;
  revision: number;
  name?: string | null;
  definition: WorkflowDefinition;
  validation_report: WorkflowValidationReport;
  input_hash: string;
  created_at: string;
};

export type WorkflowVersionSummary = {
  id: string;
  workflow_id: string;
  revision: number;
  name?: string | null;
  input_hash: string;
  created_at: string;
};

export type WorkflowVersionSummaryPage = {
  items: WorkflowVersionSummary[];
  next_cursor: string | null;
};
