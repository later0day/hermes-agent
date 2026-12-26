// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import bundle from '../../../plugins/kanban/dashboard/dist/index.js?raw'
import { fetchJSON } from '@/lib/api'
import { exposePluginSDK, getPluginComponent } from './registry'

vi.mock('@/lib/api', async original => ({
  ...(await original<typeof import('@/lib/api')>()),
  fetchJSON: vi.fn(),
  buildWsUrl: vi.fn(() => new Promise<string>(() => {}))
}))

interface TaskFixture {
  id: string
  title: string
  status: string
  priority: number
  assignee: string | null
  created_at: number
  current_run_started_at?: number
  last_heartbeat_at?: number
  last_failure_error?: string
  current_run_source_status?: 'ready' | 'review' | null
}
const statuses = ['triage', 'todo', 'scheduled', 'ready', 'running', 'blocked', 'review', 'done']
let tasks: TaskFixture[]
let root: Root
let host: HTMLDivElement

function element<T extends Element>(selector: string): T {
  const result = document.querySelector<T>(selector)
  if (!result) throw new Error(`Missing control: ${selector}`)
  return result
}
async function click(text: string) {
  const button = Array.from(host.querySelectorAll('button')).find(node => node.textContent === text)
  if (!button) throw new Error(`Missing action: ${text}`)
  await act(async () => {
    button.click()
  })
}
async function change(selector: string, value: string) {
  const control = element<HTMLSelectElement | HTMLTextAreaElement>(selector)
  const prototype = control instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLSelectElement.prototype
  await act(async () => {
    Object.getOwnPropertyDescriptor(prototype, 'value')!.set!.call(control, value)
    control.dispatchEvent(new Event(control instanceof HTMLTextAreaElement ? 'input' : 'change', { bubbles: true }))
  })
}
async function mount() {
  exposePluginSDK()
  // Load the shipped entry through real SDK registration, as the host script loader does.
  new Function(bundle)()
  const Board = getPluginComponent('kanban')
  if (!Board) throw new Error('The Kanban plugin did not register')
  await act(async () => {
    root.render(createElement(Board))
  })
}
beforeEach(() => {
  ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  window.localStorage.clear()
  localStorage.clear()
  tasks = []
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  vi.mocked(fetchJSON).mockImplementation(async (url, options) => {
    const path = new URL(String(url), 'http://localhost').pathname
    if (path.endsWith('/tasks') && options?.method === 'POST')
      throw new Error('503: {"detail":"Please retry; the request was not saved"}')
    if (path.includes('/tasks/') && options?.method === 'PATCH') return { ok: true } as never
    if (path.endsWith('/board'))
      return {
        columns: statuses.map(name => ({ name, tasks: tasks.filter(task => task.status === name) })),
        tenants: [],
        assignees: ['engineer'],
        history: [],
        now: 1_800_000_000
      } as never
    if (path.endsWith('/boards'))
      return { boards: [{ slug: 'default', name: 'Default', total: tasks.length }], current: 'default' } as never
    if (path.endsWith('/orchestration')) return { auto_decompose: true } as never
    if (path.endsWith('/profiles')) return { profiles: [] } as never
    if (path.endsWith('/config')) return {} as never
    throw new Error(`Unexpected request: ${path}`)
  })
})
afterEach(async () => {
  await act(async () => {
    root.unmount()
  })
  host.remove()
  vi.clearAllMocks()
})

describe('Kanban task decisions', () => {
  it('shows automatic processing before creation and keeps a failed draft', async () => {
    await mount()
    const mode = Array.from(host.querySelectorAll('button')).find(button =>
      button.textContent?.includes('Orchestration:')
    )
    expect(mode).toBeDefined()
    expect(mode?.closest('details')).toBeNull()
    expect(host.textContent).toContain('eligible for automatic decomposition')
    await click('Add requirement')
    const dialog = element<HTMLElement>('[role="dialog"]')
    expect(dialog.dataset.slot).toBe('dialog-content')
    expect(dialog.textContent).toContain('eligible for automatic decomposition')
    await change('#kanban-requirement-title', 'Keep this requirement after failure')
    const submit = element<HTMLButtonElement>('button[type="submit"]')
    await act(async () => {
      submit.click()
    })
    expect(element<HTMLTextAreaElement>('#kanban-requirement-title').value).toBe('Keep this requirement after failure')
    expect(dialog.textContent).toContain('Please retry; the request was not saved')
    expect(submit.disabled).toBe(false)
    expect(vi.mocked(fetchJSON).mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(1)
    const workspace = dialog.querySelector<HTMLButtonElement>('[role="combobox"]')!
    await act(async () => {
      workspace.click()
    })
    expect(dialog.querySelector('[role="listbox"]')).not.toBeNull()
    await act(async () => {
      workspace.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    })
    expect(document.querySelector('[role="dialog"]')).toBe(dialog)
    expect(dialog.querySelector('[role="listbox"]')).toBeNull()
    expect(element<HTMLTextAreaElement>('#kanban-requirement-title').value).toBe('Keep this requirement after failure')
  })
  it('keeps exact states and exposes runtime evidence and a non-drag transition', async () => {
    tasks = [
      {
        id: 'running-task',
        title: 'Running example',
        status: 'running',
        priority: 2,
        assignee: 'engineer',
        created_at: 1_700_000_000,
        current_run_started_at: 1_799_999_000,
        last_heartbeat_at: 1_799_999_990
      },
      {
        id: 'blocked-task',
        title: 'Blocked example',
        status: 'blocked',
        priority: 3,
        assignee: 'engineer',
        created_at: 1_700_000_000,
        last_failure_error: 'Credentials must be configured'
      },
      {
        id: 'review-task',
        title: 'Review example',
        status: 'review',
        priority: 1,
        assignee: 'engineer',
        created_at: 1_700_000_000
      }
    ]
    await mount()
    await click('Original states')
    expect(host.querySelectorAll('[data-kanban-column]')).toHaveLength(8)
    await click('List')
    const table = element<HTMLTableElement>('table')
    expect(table.textContent).toContain('Current run started')
    expect(table.textContent).toContain('Last heartbeat')
    expect(table.textContent).toContain('Credentials must be configured')
    expect(table.textContent).toContain('Waiting for a reviewer')
    expect(table.textContent).not.toContain('Waiting for your approval')
    const status = element<HTMLButtonElement>('[role="combobox"][aria-label="Change status: Blocked example"]')
    await act(async () => {
      status.click()
    })
    const ready = Array.from(document.querySelectorAll<HTMLElement>('[role="option"]')).find(
      option => option.textContent === 'Ready'
    )!
    await act(async () => {
      ready.click()
    })
    const patch = vi
      .mocked(fetchJSON)
      .mock.calls.find(([url, options]) => String(url).includes('/tasks/blocked-task') && options?.method === 'PATCH')
    expect(JSON.parse(String(patch?.[1]?.body))).toEqual({ status: 'ready' })
    expect(host.querySelector('.hermes-kanban-drawer')).toBeNull()
  })
  it('shows five workflow groups and keeps blocked tasks in the attention view', async () => {
    tasks = [
      {
        id: 'scheduled',
        title: 'Wait for time',
        status: 'scheduled',
        priority: 1,
        assignee: 'engineer',
        created_at: 1
      },
      {
        id: 'reviewing',
        title: 'Review in progress',
        status: 'running',
        current_run_source_status: 'review',
        priority: 1,
        assignee: 'engineer',
        created_at: 1
      },
      { id: 'blocked', title: 'Missing input', status: 'blocked', priority: 1, assignee: 'engineer', created_at: 1 }
    ]
    await mount()
    expect(host.querySelectorAll('.hermes-kanban-column')).toHaveLength(5)
    expect(element<HTMLElement>('#kanban-column-waiting').textContent).toContain('Wait for time')
    expect(element<HTMLElement>('#kanban-column-validation').textContent).toContain('Review in progress')
    expect(element<HTMLElement>('.hermes-kanban-attention-strip').textContent).toContain('Missing input')
    expect(host.querySelector('#kanban-column-working [data-task-id="reviewing"]')).toBeNull()
    await click('Needs attention')
    expect(element<HTMLTableElement>('table').textContent).toContain('Missing input')
    expect(element<HTMLTableElement>('table').textContent).not.toContain('Wait for time')
    expect(vi.mocked(fetchJSON).mock.calls.some(([, options]) => options?.method === 'PATCH')).toBe(false)
  })
})
