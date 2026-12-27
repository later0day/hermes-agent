import { beforeEach, describe, expect, it, vi } from 'vitest'

import { retireResumedSessionTile } from './resume-tile'

const { tiles, closeSessionTile } = vi.hoisted(() => ({
  tiles: { get: vi.fn() },
  closeSessionTile: vi.fn()
}))

vi.mock('@/store/session-states', () => ({ $sessionTiles: tiles, closeSessionTile }))

beforeEach(() => vi.clearAllMocks())

describe('retireResumedSessionTile', () => {
  it('retires only the tile whose session is being resumed in the foreground', () => {
    tiles.get.mockReturnValue([{ storedSessionId: 'target' }, { storedSessionId: 'other' }])
    retireResumedSessionTile('target')
    expect(closeSessionTile).toHaveBeenCalledExactlyOnceWith('target')
  })

  it('does not write tile state for a session that is not tiled', () => {
    tiles.get.mockReturnValue([{ storedSessionId: 'other' }])
    retireResumedSessionTile('target')
    expect(closeSessionTile).not.toHaveBeenCalled()
  })
})
