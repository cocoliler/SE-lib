import type { PlanningRoles, PlanningStrategy } from './api/generated/contracts';

export const strategyLabel: Record<PlanningStrategy, string> = {
  auto: '自动选择', direct: '直接生成', staged: '分阶段生成',
};

const stageLabels: Readonly<Record<string, string>> = {
  direct: '生成完整任务', outline: '生成任务概要', refine: '细化重点任务',
  repair: '修复校验问题', review: '审查任务', complete: '已生成任务提案',
};

export function planningStageLabel(stage: string): string {
  return stageLabels[stage] ?? stage;
}

const roleNames = {
  planner: '规划者', refiner: '细化者', reviewer: '审查者',
} as const;

export function PlanningRoleOptions({ roles, onChange }: {
  roles: PlanningRoles;
  onChange(roles: PlanningRoles): void;
}) {
  return <details>
    <summary>规划角色</summary>
    {(Object.keys(roleNames) as (keyof PlanningRoles)[]).map((key) => {
      const role = roles[key];
      const update = (fields: Partial<NonNullable<typeof role>>) =>
        onChange({ ...roles, [key]: { ...role, ...fields } });
      return <details key={key}>
        <summary>{roleNames[key]}</summary>
        <label>模型<input maxLength={120} value={role?.model ?? ''} placeholder="服务端默认"
          onChange={(event) => update({ model: event.target.value })} /></label>
        <label>能力（用逗号分隔）<input maxLength={1200} value={role?.capabilities?.join(',') ?? ''}
          onChange={(event) => update({ capabilities: event.target.value.split(/[,，]/) })} /></label>
        <label>补充指令<textarea maxLength={1200} value={role?.instructions ?? ''}
          onChange={(event) => update({ instructions: event.target.value })} /></label>
      </details>;
    })}
  </details>;
}

export function cleanPlanningRoles(roles: PlanningRoles): PlanningRoles | null {
  const result: PlanningRoles = {};
  for (const key of Object.keys(roleNames) as (keyof PlanningRoles)[]) {
    const role = roles[key];
    if (!role) continue;
    const capabilities = (role.capabilities ?? []).map((item) => item.trim()).filter(Boolean);
    if (capabilities.length > 12 || capabilities.some((item) => item.length > 100)) {
      throw new Error(roleNames[key] + '最多配置 12 项能力，每项最多 100 个字符。');
    }
    const model = role.model?.trim() || null;
    const instructions = role.instructions?.trim() || null;
    if (model || instructions || capabilities.length) result[key] = { model, capabilities, instructions };
  }
  return Object.keys(result).length ? result : null;
}
