# modmind-shell

**The Hardened Shell. You bring the Core.**

A Nostr-native command center dashboard for the Vertical AI / ZeroClaw ecosystem.
Static Next.js export. Vercel for CDN. Everything else is yours.

Built by BleakNarratives. Architected with v0 + Claude.

---

## Architecture

```
Vercel CDN
  └── Next.js static export (this repo)
        ├── Nostr relay subscriptions (direct, client-side)
        ├── AgentAuthority context (YOUR crypto goes here)
        ├── Crisis Mode UI (localStorage persistent)
        └── Relay Health Monitor (live ping, hot-swap)
```

**Shell (this repo):** UI, state, relay management, crisis mode  
**Core (yours):** NIP-07 signing, NIP-44 encryption, swarm logic

---

## Features

- **Live Nostr Log Stream** — subscribes to agent pubkeys, terminal-style display
- **Crisis Mode** — one toggle, full red-alert UI, command bar, swarm macros
- **Relay Health Sidebar** — live ping, latency display, add/remove/toggle relays
- **AgentAuthority Provider** — injection point for your crypto module
- **Static export** — `npm run build` → `/out` → deploy anywhere

---

## Setup

```bash
npm install
cp .env.example .env.local
# fill in your pubkeys and relay preferences
npm run dev
```

To deploy:
```bash
npm run build
# /out folder is your deployable static site
```

---

## Inject Your Crypto

```typescript
import { AgentAuthorityProvider } from '@/lib/context/AgentAuthority'
import { myNIP44Module } from './your-crypto-module'

<AgentAuthorityProvider cryptoModule={myNIP44Module}>
  <CommandCenterLayout ... />
</AgentAuthorityProvider>
```

---

## What's Missing (The Core)

- NIP-07 browser extension detection + signing
- NIP-44 encrypted command dispatch
- Actual command routing to Force-Multiplier / ZeroClaw
- Brown Hat logic (yours to define)

---

*She doesn't accept excuses. She ships.*  
*Bleak Narratives was here.*
