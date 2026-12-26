import { $sessionTiles, closeSessionTile } from '@/store/session-states'

export function retireResumedSessionTile(storedSessionId: string): void {
  if ($sessionTiles.get().some(tile => tile.storedSessionId === storedSessionId)) {
    closeSessionTile(storedSessionId)
  }
}
