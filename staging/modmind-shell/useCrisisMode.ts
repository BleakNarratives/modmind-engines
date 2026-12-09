// Author: BleakNarratives
// Filename: useCrisisMode.ts
// Path: modmind-shell/lib/hooks/useCrisisMode.ts
'use client'

import { useState, useCallback, useEffect } from 'react'

export interface CrisisModeState {
  active: boolean
  severity: 'normal' | 'warning' | 'critical'
  autoLog: boolean
  commandBarVisible: boolean
  lastTriggeredAt: number | null
}

export function useCrisisMode() {
  const [state, setState] = useState<CrisisModeState>({
    active: false,
    severity: 'normal',
    autoLog: false,
    commandBarVisible: false,
    lastTriggeredAt: null,
  })

  useEffect(() => {
    const saved = localStorage.getItem('crisisMode')
    if (saved) {
      try { setState(JSON.parse(saved)) } catch (e) {}
    }
  }, [])

  useEffect(() => {
    localStorage.setItem('crisisMode', JSON.stringify(state))
  }, [state])

  const toggle = useCallback(() => {
    setState((prev) => ({
      ...prev,
      active: !prev.active,
      lastTriggeredAt: Date.now(),
    }))
  }, [])

  const setSeverity = useCallback((severity: CrisisModeState['severity']) => {
    setState((prev) => ({ ...prev, severity }))
  }, [])

  const setAutoLog = useCallback((enabled: boolean) => {
    setState((prev) => ({ ...prev, autoLog: enabled }))
  }, [])

  const showCommandBar = useCallback(() => {
    setState((prev) => ({ ...prev, commandBarVisible: true }))
  }, [])

  const hideCommandBar = useCallback(() => {
    setState((prev) => ({ ...prev, commandBarVisible: false }))
  }, [])

  return { state, toggle, setSeverity, setAutoLog, showCommandBar, hideCommandBar }
}
