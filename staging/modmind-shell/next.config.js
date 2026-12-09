// Author: BleakNarratives
// Filename: next.config.js
// Path: modmind-shell/next.config.js

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: 'export',
  trailingSlash: false,
  reactStrictMode: true,
  env: {
    NEXT_PUBLIC_NOSTR_RELAY_1: process.env.NEXT_PUBLIC_NOSTR_RELAY_1,
    NEXT_PUBLIC_NOSTR_RELAY_2: process.env.NEXT_PUBLIC_NOSTR_RELAY_2,
    NEXT_PUBLIC_NOSTR_RELAY_3: process.env.NEXT_PUBLIC_NOSTR_RELAY_3,
    NEXT_PUBLIC_FORCE_MULTIPLIER_PUBKEY: process.env.NEXT_PUBLIC_FORCE_MULTIPLIER_PUBKEY,
    NEXT_PUBLIC_MODMIND_PUBKEY: process.env.NEXT_PUBLIC_MODMIND_PUBKEY,
  },
}

module.exports = nextConfig
