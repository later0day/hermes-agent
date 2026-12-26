import { describe, expect, it } from 'vitest'

import { needsAttention, projectFlow, taskSignal } from './presentation'
import type { KanbanTask } from './types'

const task = (id: string, status: string, rest: Partial<KanbanTask> = {}): KanbanTask => ({
  id,
  status,
  title: id,
  ...rest
})

describe('workflow presentation preserves execution facts', () => {
  it('groups waiting and review runs without changing status or queue order', () => {
    const queued = [task('dependency', 'todo'), task('clock', 'scheduled'), task('ready', 'ready')]
    const reviewRun = task('review-run', 'running', { current_run_source_status: 'review' })
    const legacyRun = task('legacy-run', 'running')
    const groups = projectFlow([
      { name: 'todo', tasks: queued.slice(0, 1) },
      { name: 'scheduled', tasks: queued.slice(1, 2) },
      { name: 'ready', tasks: queued.slice(2) },
      { name: 'running', tasks: [reviewRun, legacyRun] },
      { name: 'blocked', tasks: [task('blocked', 'blocked')] },
      { name: 'archived', tasks: [task('archived', 'archived')] },
      { name: 'custom', tasks: [task('future', 'custom')] }
    ])
    expect(groups.find(group => group.name === 'waiting')?.tasks).toEqual(queued)
    expect(groups.find(group => group.name === 'validation')?.tasks).toEqual([reviewRun])
    expect(groups.find(group => group.name === 'working')?.tasks).toEqual([legacyRun])
    expect(groups.find(group => group.name === 'other')?.tasks[0].id).toBe('future')
    expect(groups.flatMap(group => group.tasks).some(item => item.id === 'blocked')).toBe(false)
    expect(groups.find(group => group.name === 'completed')?.tasks[0].id).toBe('archived')
    expect(reviewRun.status).toBe('running')
    expect(taskSignal(legacyRun)).toBe('unknownRun')
    expect(taskSignal(reviewRun)).toBe('reviewing')
  })

  it('does not confuse queued fallback or stale block fields with an intervention', () => {
    const ready = task('queued', 'ready', { block_kind: 'needs_input' })
    expect(needsAttention(ready)).toBe(true)
    expect(needsAttention(ready, 'default-agent')).toBe(false)
    expect(taskSignal(ready, 'default-agent')).toBe('queued')
    expect(needsAttention(task('running', 'running', { block_kind: 'needs_input' }))).toBe(false)
    expect(needsAttention(task('blocked', 'blocked'))).toBe(true)
    expect(needsAttention(task('review', 'review'))).toBe(false)
    expect(needsAttention(task('done', 'done', { warnings: { count: 1 } }))).toBe(false)
  })
})
