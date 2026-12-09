// Author: BleakNarratives
// Filename: AgentAuthority.ts
// Path: modmind-shell/lib/context/AgentAuthority.ts
// This is the injection point. You bring the crypto. This holds the interface.
'use client'

import React, { createContext, useContext, ReactNode } from 'react'

export interface CryptoModule {
  signCommand: (command: Record<string, any>) => Promise<string>
  verifyCommand: (command: string, signature: string) => Promise<boolean>
  decryptLog: (encryptedContent: string, pubkey: string) => Promise<string>
  encryptCommand: (payload: Record<string, any>, recipientPubkey: string) => Promise<string>
  getCurrentPubkey: () => Promise<string | null>
  isReady: () => boolean
}

export interface AgentAuthorityContextType {
  crypto: CryptoModule | null
  isInitialized: boolean
  error: string | null
  initialize: (module: CryptoModule) => void
  shutdown: () => void
}

const AgentAuthorityContext = createContext<AgentAuthorityContextType | undefined>(undefined)

export function AgentAuthorityProvider({
  children,
  cryptoModule,
}: {
  children: ReactNode
  cryptoModule?: CryptoModule
}) {
  const [crypto, setCrypto] = React.useState<CryptoModule | null>(cryptoModule || null)
  const [isInitialized, setIsInitialized] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)

  const initialize = React.useCallback((module: CryptoModule) => {
    try {
      if (!module.isReady()) {
        setError('Crypto module not ready')
        return
      }
      setCrypto(module)
      setIsInitialized(true)
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Initialization failed')
    }
  }, [])

  const shutdown = React.useCallback(() => {
    setCrypto(null)
    setIsInitialized(false)
  }, [])

  return (
    <AgentAuthorityContext.Provider value={{ crypto, isInitialized, error, initialize, shutdown }}>
      {children}
    </AgentAuthorityContext.Provider>
  )
}

export function useAgentAuthority() {
  const context = useContext(AgentAuthorityContext)
  if (!context) throw new Error('useAgentAuthority must be used within AgentAuthorityProvider')
  return context
}
