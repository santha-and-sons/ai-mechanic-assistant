// Which optional features the server has switched on (/api/config), asked once and shared by every
// screen. The last answer is kept on the phone and used straight away, and a failed or slow call is
// tried again (and again when the app comes back to the front), so a hiccup after the app sat idle
// can't hide the number plate box or the LEMON results any more.
import * as SecureStore from 'expo-secure-store';
import { useEffect, useState } from 'react';
import { AppState } from 'react-native';

import { api, isAuthError } from './api';

export type Config = { rego_lookup: boolean; uploads: boolean; catalogue: boolean; feedback: boolean };

let current: Config | null = null;
let asking: Promise<void> | null = null;
let asked = 0;  // when it last answered
const subs = new Set<(c: Config) => void>();
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

function set(c: Config, keep = true) {
  current = c;
  subs.forEach((f) => f(c));
  if (keep) SecureStore.setItemAsync('config', JSON.stringify(c)).catch(() => {});
}

/** Ask the server again (at most once a minute unless `force`); retries a few times on failure. */
export function refreshConfig(force = false): Promise<void> {
  if (asking || (!force && Date.now() - asked < 60_000)) return asking ?? Promise.resolve();
  asking = (async () => {
    for (let i = 0; i < 4; i++) {
      try {
        set(await api<Config>('/api/config', { timeout: 20_000 }));
        asked = Date.now();
        return;
      } catch (e) {
        if (isAuthError(e)) return;
        await wait(1500 * 2 ** i);
      }
    }
  })().finally(() => { asking = null; });
  return asking;
}

SecureStore.getItemAsync('config')
  .then((s) => { if (s && !current) set(JSON.parse(s) as Config, false); })
  .catch(() => {});
AppState.addEventListener('change', (s) => { if (s === 'active') refreshConfig(); });

/** The server's features: the last known answer at once (null only on the very first run). */
export function useConfig(): Config | null {
  const [cfg, setCfg] = useState<Config | null>(current);
  useEffect(() => {
    subs.add(setCfg);
    if (current) setCfg(current);
    refreshConfig();
    return () => { subs.delete(setCfg); };
  }, []);
  return cfg;
}
