import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Background, Controls, Handle, MarkerType, MiniMap, Position, ReactFlow, ReactFlowProvider,
  ViewportPortal, applyNodeChanges, type Connection, type Edge, type Node, type NodeChange,
  type NodeProps,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import type { WorkflowDefinition, WorkflowValidationReport } from './api/generated/contracts';
import {
  groupIssuesByNode, layoutScope, nodeDetail, nodeKind, nodeLabel, nodePorts,
  subflowTarget, type Point, type WorkflowNode, type WorkflowScope,
} from './workflow';
import { isNodeLocked } from './workflow-edit';
import { groupFramesOf, type WorkflowGroup } from './workflow-layout';

type CardData = {
  node: WorkflowNode;
  detail: string;
  errors: number;
  warnings: number;
  locked: boolean;
};

type FlowNode = Node<CardData, 'workflow'>;

function handleTop(index: number, total: number): string {
  return ((index + 1) / (total + 1)) * 100 + '%';
}

function NodeCard({ data, selected }: NodeProps<FlowNode>) {
  const { node, detail, errors, warnings, locked } = data;
  const kind = nodeKind(node);
  const ports = nodePorts(node);
  return <div className={'workflow-card kind-' + kind + (errors ? ' has-error' : '') + (locked ? ' is-locked' : '')}
    data-selected={selected} data-locked={locked || undefined}>
    {ports.inputs.map((port, index) => <Handle key={'in-' + port.port} id={port.port} type="target"
      position={Position.Left} style={{ top: handleTop(index, ports.inputs.length) }} aria-label={'输入 ' + port.port} />)}
    <span className="workflow-kind">{nodeLabel(node)}</span>
    <strong>{node.name || node.node_id}</strong>
    {detail && <span className="workflow-detail">{detail}</span>}
    <code>{node.node_id}</code>
    <div className="workflow-flags">
      {errors > 0 && <span className="workflow-flag error">{errors} 错误</span>}
      {warnings > 0 && <span className="workflow-flag warning">{warnings} 警告</span>}
      {locked && <span className="workflow-flag locked">已锁定</span>}
      {kind === 'subflow' && <span className="workflow-flag drill">双击进入</span>}
    </div>
    {ports.outputs.map((port, index) => <Handle key={'out-' + port.port} id={port.port} type="source"
      position={Position.Right} style={{ top: handleTop(index, ports.outputs.length) }} aria-label={'输出 ' + port.port} />)}
  </div>;
}

const nodeTypes = { workflow: NodeCard };

/** 小地图上的节点配色，与画布卡片的左边框色保持一致。 */
const minimapColors: Record<string, string> = {
  start: '#16a34a', end: '#16a34a',
  condition: '#f59e0b', human: '#f59e0b', merge: '#f59e0b', loop: '#f59e0b',
  llm: '#7a5af8', agent: '#7a5af8', multi_agent: '#7a5af8', tool: '#7a5af8',
  code: '#0891b2', http: '#0891b2', knowledge_retrieval: '#0891b2',
  subflow: '#2563eb',
  task: '#64748b',
};

function minimapColor(type: string): string {
  return minimapColors[type] ?? '#64748b';
}

type Props = {
  definition: WorkflowDefinition;
  report: WorkflowValidationReport;
  scope: WorkflowScope;
  /** 当前选中的节点 ID 集合（多选）。 */
  selection: string[];
  /** 选中的连线；用于「在连线上插入节点」。 */
  selectedEdge: { source: string; sourcePort: string; target: string; targetPort: string } | null;
  theme: 'light' | 'dark';
  /** 主画布保存过的坐标；缺省时用确定性布局。 */
  positions: Record<string, Point>;
  editable: boolean;
  /** 检查器聚焦的节点；只切换右侧面板的目标，不改动画布选区。 */
  focus(id: string | null): void;
  /** 选中集合变化（框选或 Ctrl 点选）。 */
  onSelection(ids: string[]): void;
  selectEdge(edge: { source: string; sourcePort: string; target: string; targetPort: string } | null): void;
  drill(moduleId: string): void;
  /** 批量写回坐标；一次拖动会同时移动整组选中节点。 */
  moveNodes(entries: { id: string; point: Point }[]): void;
  /** 视觉分组容器；纯视图，不进工作流定义。 */
  groups: WorkflowGroup[];
  connect(source: string, sourcePort: string, target: string, targetPort: string): void;
  removeNodes(ids: string[]): void;
  removeEdges(edges: { source: string; sourcePort: string; target: string; targetPort: string }[]): void;
  canConnect(source: string, sourcePort: string, target: string, targetPort: string): boolean;
};

function Graph({
  definition, report, scope, selection, selectedEdge, theme, positions, editable,
  focus, onSelection, selectEdge, drill, moveNodes, connect, removeNodes, removeEdges, canConnect,
  groups,
}: Props) {
  const layout = useMemo(() => layoutScope(scope), [scope]);
  const grouped = useMemo(
    () => groupIssuesByNode(definition, report, scope),
    [definition, report, scope],
  );
  const nodes = useMemo<FlowNode[]>(() => scope.nodes.map((node) => {
    const found = grouped.get(node.node_id) ?? [];
    const locked = isNodeLocked(node);
    return {
      id: node.node_id,
      type: 'workflow',
      position: positions[node.node_id] ?? layout[node.node_id] ?? { x: 0, y: 0 },
      selected: selection.includes(node.node_id),
      // 锁定节点不可拖动，也不可被 Delete 键删除。
      draggable: editable && !locked,
      deletable: editable && !locked,
      data: {
        node,
        detail: nodeDetail(node),
        errors: found.filter((issue) => issue.severity === 'error').length,
        warnings: found.filter((issue) => issue.severity === 'warning').length,
        locked,
      },
      ariaLabel: (node.name || node.node_id) + ' · ' + nodeLabel(node),
    };
  }), [scope, layout, positions, grouped, selection, editable]);
  const edges = useMemo<Edge[]>(() => scope.edges.map((edge, index) => ({
    id: [edge.source_node_id, edge.source_port, edge.target_node_id, edge.target_port, index].join(':'),
    source: edge.source_node_id,
    target: edge.target_node_id,
    sourceHandle: edge.source_port,
    targetHandle: edge.target_port,
    selected: !!selectedEdge && selectedEdge.source === edge.source_node_id
      && selectedEdge.sourcePort === edge.source_port
      && selectedEdge.target === edge.target_node_id
      && selectedEdge.targetPort === edge.target_port,
    markerEnd: { type: MarkerType.ArrowClosed, color: '#64748b' },
    style: { stroke: '#64748b', strokeWidth: 1.5 },
  })), [scope, selectedEdge]);

  // 拖动期间由 React Flow 本地状态接管坐标，停手后再写回面板与布局存储。
  const [dragged, setDragged] = useState<FlowNode[]>(nodes);
  useEffect(() => { setDragged(nodes); }, [nodes]);
  const onNodesChange = useCallback((changes: NodeChange<FlowNode>[]) => {
    setDragged((current) => applyNodeChanges(changes, current));
  }, []);

  // 选区回传要保持引用稳定：React Flow 的选区监听在回调引用变化时会重复触发。
  const handleSelectionChange = useCallback((params: { nodes: FlowNode[] }) => {
    onSelection(params.nodes.map((item) => item.id));
  }, [onSelection]);

  // 分组框跟着成员节点的实时坐标走，拖动成员时框会同步移动。
  const groupFrames = useMemo(
    () => groupFramesOf(groups, dragged.map((node) => ({ id: node.id, position: node.position }))),
    [groups, dragged],
  );
  const groupById = useMemo(
    () => new Map(groups.map((group) => [group.id, group])),
    [groups],
  );

  return <section className="workflow-graph" aria-label="工作流画布">
    <ReactFlow<FlowNode, Edge> nodes={dragged} edges={edges} nodeTypes={nodeTypes} colorMode={theme}
      onNodesChange={onNodesChange}
      fitView fitViewOptions={{ padding: 0.25, maxZoom: 1.1 }}
      deleteKeyCode={editable ? ['Backspace', 'Delete'] : null}
      minZoom={0.25} maxZoom={2} nodesDraggable={editable} nodesConnectable={editable}
      zoomOnDoubleClick={false}
      elementsSelectable
      onSelectionChange={handleSelectionChange}
      isValidConnection={(connection) => {
        const { source, target, sourceHandle, targetHandle } = connection;
        if (!source || !target || !sourceHandle || !targetHandle) return false;
        return canConnect(source, sourceHandle, target, targetHandle);
      }}
      onConnect={(connection: Connection) => {
        if (connection.source && connection.target && connection.sourceHandle && connection.targetHandle) {
          connect(connection.source, connection.sourceHandle, connection.target, connection.targetHandle);
        }
      }}
      // 一次拖动会带动整组选中节点，第三参数给出被拖动的节点全集。
      onNodeDragStop={(_, node, moved) => moveNodes(moved.map((item) => ({
        id: item.id,
        point: { x: item.position.x, y: item.position.y },
      })))}
      onNodesDelete={(removed) => removeNodes(removed.map((node) => node.id))}
      onEdgesDelete={(removed) => removeEdges(removed.map((edge) => ({
        source: edge.source,
        sourcePort: String(edge.sourceHandle ?? ''),
        target: edge.target,
        targetPort: String(edge.targetHandle ?? ''),
      })))}
      onNodeClick={(_, node) => { focus(node.id); selectEdge(null); }}
      onEdgeClick={(_, edge) => selectEdge({
        source: edge.source,
        sourcePort: String(edge.sourceHandle ?? ''),
        target: edge.target,
        targetPort: String(edge.targetHandle ?? ''),
      })}
      onNodeDoubleClick={(_, node) => {
        const target = subflowTarget(node.data.node);
        if (target) drill(target);
      }}
      onPaneClick={() => { focus(null); selectEdge(null); }}>
      <Background gap={20} size={1} color={theme === 'dark' ? '#33435b' : '#b7c4d4'} />
      <Controls showInteractive={false} />
      <MiniMap pannable zoomable style={{ width: 124, height: 78 }}
        nodeColor={(item) => minimapColor((item.data as CardData | undefined)?.node?.type ?? '')}
        maskColor={theme === 'dark' ? 'rgba(15,23,42,0.55)' : 'rgba(226,232,240,0.55)'} />
      <ViewportPortal>
        {groupFrames.map((frame) => <div key={frame.id} className="workflow-group-frame"
          style={{ transform: `translate(${frame.x}px, ${frame.y}px)`, width: frame.width, height: frame.height }}
          title="点击选中分组内的节点"
          onClick={() => {
            const group = groupById.get(frame.id);
            if (group) onSelection(group.nodeIds);
          }}>
          <span className="workflow-group-title">{frame.title}</span>
        </div>)}
      </ViewportPortal>
    </ReactFlow>
  </section>;
}

export function WorkflowGraphCanvas(props: Props) {
  return <ReactFlowProvider key={props.scope.id}>
    <Graph {...props} />
  </ReactFlowProvider>;
}
