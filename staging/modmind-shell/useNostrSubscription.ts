// Author: BleakNarratives
// Filename: useNostrSubscription.ts
// Path: modmind-shell/lib/hooks/useNostrSubscription.ts
'use client'

import { useEffect, useRef, useCallback, useState } from 'react'
import { SimplePool, Event } from 'nostr-tools'

export interface NostrLogEntry {
  id: string
  pubkey: string
  content: string
  timestamp: number
  tags: string[][]
  kind: number
}

interface UseNostrSubscriptionOptions {
  relays: string[]
  filter: {
    kinds?: number[]
    authors?: string[]
    since?: number
    until?: number
    limit?: number
  }
  onEvent?: (event: NostrLogEntry) => void
  autoConnect?: boolean
}

export function useNostrSubscription({
  relays,
  filter,
  onEvent,
  autoConnect = true,
}: UseNostrSubscriptionOptions) {
  const poolRef = useRef<SimplePool | null>(null)
  const [events, setEvents] = useState<NostrLogEntry[]>([])
  const [isConnected, setIsConnected] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const connect = useCallback(async () => {
    try {
      poolRef.current = new SimplePool()
      setIsConnected(true)
      setError(null)

      const sub = poolRef.current.sub(relays, [filter])

      sub.on('event', (event: Event) => {
        const logEntry: NostrLogEntry = {
          id: event.id,
          pubkey: event.pubkey,
          content: event.content,
          timestamp: event.created_at,
          tags: event.tags,
          kind: event.kind,
        }
        setEvents((prev) => [logEntry, ...prev].slice(0, 500))
        onEvent?.(logEntry)
      })

      sub.on('eose', () => {
        console.log('[Nostr] Subscription live')
      })

      return sub
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Connection failed'
      setError(message)
      setIsConnected(false)
    }
  }, [relays, filter, onEvent])

  const disconnect = useCallback(() => {
    if (poolRef.current) {
      poolRef.current.close()
      poolRef.current = null
      setIsConnected(false)
    }
  }, [])

  useEffect(() => {
    if (autoConnect) connect()
    return () => { disconnect() }
  }, [autoConnect, connect, disconnect])

  return { events, isConnected, error, connect, disconnect }
}
