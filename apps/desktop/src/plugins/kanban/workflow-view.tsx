import { Button, Codicon } from '@hermes/plugin-sdk'
import { type ReactNode } from 'react'

import { type BoardView, type FlowStage, needsAttention, projectFlow, taskSignal } from './presentation'
import { columnMeta, type KanbanBoard, type KanbanTask } from './types'
import { useDefaultAssignee, useKanban, useOrchestration } from './ui'

interface ViewTabsProps {
  value: BoardView
  onChange: (view: BoardView) => void
}

export function WorkflowTabs({ value, onChange }: ViewTabsProps) {
  const k = useKanban()
  return (
    <nav
      aria-label={k.flow.flow}
      className="flex shrink-0 flex-wrap gap-1 border-b border-(--ui-stroke-tertiary) px-4 pb-2"
    >
      {(['flow', 'attention', 'history', 'states'] as const).map(view => (
        <Button
          aria-pressed={value === view}
          key={view}
          onClick={() => onChange(view)}
          size="sm"
          variant={value === view ? 'secondary' : 'ghost'}
        >
          {k.flow[view]}
        </Button>
      ))}
    </nav>
  )
}

export function AutomationSummary({ enabled = true }: { enabled?: boolean }) {
  const k = useKanban()
  const mode = useOrchestration()?.auto_decompose
  const text =
    typeof mode === 'boolean' ? (mode ? k.flow.automationAuto : k.flow.automationManual) : k.flow.automationUnknown
  return enabled ? <p className="shrink-0 px-4 py-2 text-xs text-(--ui-text-secondary)">{text}</p> : null
}

export function TaskExecutionState({ task }: { task: KanbanTask }) {
  const k = useKanban()
  const signal = taskSignal(task, useDefaultAssignee())
  return signal ? <p className="text-xs leading-relaxed text-(--ui-text-secondary)">{k.flow[signal]}</p> : null
}

interface WorkflowBoardProps {
  board: KanbanBoard
  view: Exclude<BoardView, 'states'>
  renderTask: (task: KanbanTask) => ReactNode
  onOpen: (id: string) => void
  onView: (view: BoardView) => void
}

const tones: Record<FlowStage, string> = {
  clarify: 'triage',
  waiting: 'ready',
  working: 'running',
  validation: 'review',
  completed: 'done',
  other: 'todo'
}

export function WorkflowBoard({ board, view, renderTask, onOpen, onView }: WorkflowBoardProps) {
  const k = useKanban()
  const fallback = useDefaultAssignee()
  const tasks = board.columns.flatMap(column => column.tasks)
  const attention = tasks.filter(task => needsAttention(task, fallback))
  const history = tasks
    .filter(task => task.status === 'done' || task.status === 'archived')
    .sort((a, b) => (b.completed_at ?? b.created_at ?? 0) - (a.completed_at ?? a.created_at ?? 0))

  if (view !== 'flow') {
    const visible = view === 'attention' ? attention : history
    return (
      <section aria-label={k.flow[view]} className="flex-1 overflow-auto p-4">
        <h2 className="mb-3 text-sm font-semibold">
          {k.flow[view]} <span className="tabular-nums">{visible.length}</span>
        </h2>
        {visible.length ? (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">{visible.map(renderTask)}</div>
        ) : (
          <p className="text-sm text-(--ui-text-secondary)">
            {view === 'attention' ? k.flow.noAttention : k.flow.empty}
          </p>
        )}
      </section>
    )
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {attention.length > 0 && (
        <section
          aria-label={k.flow.attention}
          className="mx-4 mt-3 border border-(--ui-stroke-tertiary) bg-(--ui-bg-elevated) p-3"
        >
          <div className="flex items-center gap-2">
            <Codicon name="warning" size="0.9rem" />
            <h2 className="text-sm font-semibold">
              {k.flow.attention} <span className="tabular-nums">{attention.length}</span>
            </h2>
            <Button className="ml-auto" onClick={() => onView('attention')} size="xs" variant="ghost">
              {k.open}
            </Button>
          </div>
          <div className="mt-2 flex flex-wrap gap-2">
            {attention
              .filter(task => task.status === 'blocked')
              .slice(0, 3)
              .map(task => (
                <Button
                  className="max-w-full truncate"
                  key={task.id}
                  onClick={() => onOpen(task.id)}
                  size="sm"
                  variant="outline"
                >
                  {task.title || task.id}
                </Button>
              ))}
          </div>
        </section>
      )}
      <p className="px-4 pt-3 text-xs text-(--ui-text-tertiary)">{k.flow.actionsHint}</p>
      <div className="flex min-h-0 flex-1 gap-3 overflow-x-auto p-4">
        {projectFlow(board.columns).map(group => (
          <section
            aria-label={k.flow[group.name]}
            className="flex min-w-52 flex-1 flex-col rounded-lg bg-(--ui-bg-quinary)"
            key={group.name}
          >
            <div className="flex items-center gap-2 border-b border-(--ui-stroke-tertiary) p-3">
              <span className="size-2 rounded-full" style={{ background: columnMeta(tones[group.name]).tone }} />
              <h2 className="text-sm font-semibold">{k.flow[group.name]}</h2>
              <span className="ml-auto text-xs tabular-nums text-(--ui-text-secondary)">{group.tasks.length}</span>
            </div>
            <div className="flex min-h-0 flex-col gap-2 overflow-y-auto p-2">
              {(group.name === 'completed' ? group.tasks.slice(0, 5) : group.tasks).map(renderTask)}
              {!group.tasks.length && <p className="p-3 text-xs text-(--ui-text-tertiary)">{k.flow.empty}</p>}
              {group.name === 'completed' && group.tasks.length > 0 && (
                <Button onClick={() => onView('history')} size="sm" variant="ghost">
                  {k.flow.history}
                </Button>
              )}
            </div>
          </section>
        ))}
      </div>
    </div>
  )
}
