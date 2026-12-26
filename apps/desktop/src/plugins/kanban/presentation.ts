import type { KanbanColumn, KanbanTask } from './types'

export type BoardView = 'flow' | 'states' | 'attention' | 'history'
export type FlowStage = 'clarify' | 'waiting' | 'working' | 'validation' | 'completed' | 'other'
export type TaskSignal =
  | 'dependency'
  | 'awaiting'
  | 'scheduled'
  | 'unassigned'
  | 'queued'
  | 'reviewQueue'
  | 'implementing'
  | 'reviewing'
  | 'unknownRun'
  | 'blocked'

export interface FlowColumn {
  name: FlowStage
  tasks: KanbanTask[]
}

const stages: FlowStage[] = ['clarify', 'waiting', 'working', 'validation', 'completed']
const statusStage: Record<string, FlowStage> = {
  triage: 'clarify',
  todo: 'waiting',
  scheduled: 'waiting',
  ready: 'waiting',
  running: 'working',
  review: 'validation',
  done: 'completed',
  archived: 'completed'
}

export function flowStage(task: KanbanTask): FlowStage {
  return task.status === 'running' && task.current_run_source_status === 'review'
    ? 'validation'
    : (statusStage[task.status] ?? 'other')
}

export function taskSignal(task: KanbanTask, defaultAssignee = ''): TaskSignal | null {
  if (task.status === 'ready') {
    return task.assignee || defaultAssignee ? 'queued' : 'unassigned'
  }
  if (task.status === 'running') {
    const signals = { ready: 'implementing', review: 'reviewing' } as const
    return task.current_run_source_status ? (signals[task.current_run_source_status] ?? 'unknownRun') : 'unknownRun'
  }
  const signals: Record<string, TaskSignal> = {
    todo: task.pending_dependency_count ? 'dependency' : 'awaiting',
    scheduled: 'scheduled',
    review: 'reviewQueue',
    blocked: 'blocked'
  }
  return signals[task.status] ?? null
}

export function needsAttention(task: KanbanTask, defaultAssignee = ''): boolean {
  if (task.status === 'done' || task.status === 'archived') {
    return false
  }
  return (
    task.status === 'blocked' || taskSignal(task, defaultAssignee) === 'unassigned' || Boolean(task.warnings?.count)
  )
}

/** Presentation only: preserves backend queue order and never rewrites task.status. */
export function projectFlow(columns: KanbanColumn[]): FlowColumn[] {
  const groups = new Map<FlowStage, KanbanTask[]>(stages.map(stage => [stage, []]))
  for (const task of columns.flatMap(column => column.tasks)) {
    if (task.status === 'blocked') {
      continue
    }
    const stage = flowStage(task)
    if (!groups.has(stage)) {
      groups.set(stage, [])
    }
    groups.get(stage)!.push(task)
  }
  return [...groups].map(([name, tasks]) => ({ name, tasks }))
}
