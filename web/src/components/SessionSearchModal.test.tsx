// @vitest-environment jsdom

import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter, Route, Routes, useSearchParams } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { SessionSearchModal } from './SessionSearchModal'

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const { searchSessions, getSessions } = vi.hoisted(() => ({ searchSessions: vi.fn(), getSessions: vi.fn() }))

vi.mock('@/lib/api', () => ({ api: { searchSessions, getSessions } }))
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: { sessions: { noMatch: 'No match' } } }) }))

// Reads the resumed session exactly the way ChatPage does.
function ChatStub() {
  const [params] = useSearchParams()
  return <div data-testid="resumed">{params.get('resume')}</div>
}

describe('SessionSearchModal', () => {
  let host: HTMLDivElement
  let root: Root

  beforeEach(() => {
    host = document.createElement('div')
    document.body.appendChild(host)
    root = createRoot(host)
    getSessions.mockResolvedValue({ sessions: [] })
    searchSessions.mockResolvedValue({
      results: [
        { session_id: 'a&b c', snippet: 'first hit', source: 'cli', session_started: 1 },
        { session_id: 'a&b c', snippet: 'second hit', source: 'cli', session_started: 1 }
      ]
    })
  })

  afterEach(() => {
    act(() => root.unmount())
    vi.useRealTimers()
    host.remove()
  })

  it('lists each session once and opens the picked one in chat', async () => {
    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/']}>
          <Routes>
            <Route path="/" element={<SessionSearchModal open onClose={() => {}} />} />
            <Route path="/chat" element={<ChatStub />} />
          </Routes>
        </MemoryRouter>
      )
    })
    const input = host.querySelector('input')!
    await act(async () => {
      const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
      setValue.call(input, 'hit')
      input.dispatchEvent(new Event('input', { bubbles: true }))
      await new Promise(resolve => setTimeout(resolve, 300))
    })

    const rows = [...host.querySelectorAll('button')].filter(b => b.textContent?.includes('hit'))
    expect(rows).toHaveLength(1)

    await act(async () => rows[0].click())
    expect(host.querySelector('[data-testid="resumed"]')?.textContent).toBe('a&b c')
  })

  it('starts a fresh query when the palette is reopened', async () => {
    const render = (open: boolean) => root.render(
      <MemoryRouter><SessionSearchModal open={open} onClose={() => {}} /></MemoryRouter>
    )
    await act(async () => render(true))
    await act(async () => {
      const input = host.querySelector('input')!
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'previous')
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })
    expect(host.querySelector('input')?.value).toBe('previous')
    await act(async () => render(false))
    expect(host.querySelector('input')).toBeNull()
    await act(async () => render(true))
    expect(host.querySelector('input')?.value).toBe('')
  })

  it('does not let an older request overwrite the active query results', async () => {
    vi.useFakeTimers()
    let finishRecent: (value: unknown) => void = () => {}
    getSessions.mockReturnValueOnce(new Promise(resolve => { finishRecent = resolve }))
    await act(async () => root.render(
      <MemoryRouter><SessionSearchModal open onClose={() => {}} /></MemoryRouter>
    ))
    await act(async () => vi.advanceTimersByTimeAsync(0))
    await act(async () => {
      const input = host.querySelector('input')!
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'hit')
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => vi.advanceTimersByTimeAsync(200))
    expect(host.textContent).toContain('first hit')
    await act(async () => finishRecent({ sessions: [{ id: 'old', title: 'STALE RESULT' }] }))
    expect(host.textContent).toContain('first hit')
    expect(host.textContent).not.toContain('STALE RESULT')
  })
})
