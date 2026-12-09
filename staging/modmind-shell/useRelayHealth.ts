// Author: BleakNarratives
// Filename: useRelayHealth.ts
// Path: modmind-shell/lib/hooks/useRelayHealth.ts
'use client'

import { useState, useEffect, useCallback } from 'react'

export interface RelayHealth {
  url: string
  connected: boolean
  latency: number | null
  lastCheck: number
  enabled: boolean
  errors: string[]
}

export function useRelayHealth({
  relays,
  checkInterval = 10000,
  timeout = 3000,
}: {
  relays: string[]
  checkInterval?: number
  timeout?: number
}) {
  const [relayStates, setRelayStates] = useState<Map<string, RelayHealth>>(
    new Map(relays.map((url) => [url, {
      url, connected: false, latency: null,
      lastCheck: 0, enabled: true, errors: [],
    }]))
  )

  const checkRelay = useCallback(async (url: string) => {
    const startTime = performance.now()
    try {
      const ws = new WebSocket(url)
      let resolved = false

      const timeoutId = setTimeout(() => {
        if (!resolved) {
          ws.close()
          resolved = true
          setRelayStates((prev) => {
            const state = prev.get(url)
            if (!state) return prev
            return new Map(prev).set(url, {
              ...state, connected: false, lastCheck: Date.now(),
              errors: [...state.errors.slice(-4), 'Timeout'],
            })
          })
        }
      }, timeout)

      ws.onopen = () => {
        if (!resolved) {
          resolved = true
          clearTimeout(timeoutId)
          const latency = performance.now() - startTime
          setRelayStates((prev) => {
            const state = prev.get(url)
            if (!state) return prev
            return new Map(prev).set(url, {
              ...state, connected: true, latency,
              lastCheck: Date.now(), errors: [],
            })
          })
          ws.close()
        }
      }

      ws.onerror = () => {
        if (!resolved) {
          resolved = true
          clearTimeout(timeoutId)
          setRelayStates((prev) => {
            const state = prev.get(url)
            if (!state) return prev
            return new Map(prev).set(url, {
              ...state, connected: false, lastCheck: Date.now(),
              errors: [...state.errors.slice(-4), 'Connection error'],
            })
          })
        }
      }
    } catch (error) {
      setRelayStates((prev) => {
        const state = prev.get(url)
        if (!state) return prev
        return new Map(prev).set(url, {
          ...state, connected: false, lastCheck: Date.now(),
          errors: [...state.errors.slice(-4), error instanceof Error ? error.message : 'Unknown'],
        })
      })
    }
  }, [timeout])

  const toggleRelay = useCallback((url: string) => {
    setRelayStates((prev) => {
      const state = prev.get(url)
      if (!state) return prev
      return new Map(prev).set(url, { ...state, enabled: !state.enabled })
    })
  }, [])

  const addRelay = useCallback((url: string) => {
    setRelayStates((prev) => {
      if (prev.has(url)) return prev
      return new Map(prev).set(url, {
        url, connected: false, latency: null,
        lastCheck: 0, enabled: true, errors: [],
      })
    })
  }, [])

  const removeRelay = useCallback((url: string) => {
    setRelayStates((prev) => {
      const next = new Map(prev)
      next.delete(url)
      return next
    })
  }, [])

  useEffect(() => {
    const checkAll = () => relayStates.forEach((_, url) => checkRelay(url))
    checkAll()
    const interval = setInterval(checkAll, checkInterval)
    return () => clearInterval(interval)
  }, [relayStates, checkRelay, checkInterval])

  return {
    relayStates: Array.from(relayStates.values()),
    toggleRelay, addRelay, removeRelay, checkRelay,
  }
}
