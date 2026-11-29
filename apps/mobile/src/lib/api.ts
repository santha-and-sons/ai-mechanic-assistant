// The Mechanic Assistant API (the same one the web app uses), from the phone.
// Server address and app password are kept in the device's secure storage.
import Constants from 'expo-constants';
// Expo's fetch streams response bodies (answers arrive as they are written); React Native's does not.
import { fetch } from 'expo/fetch';
import * as SecureStore from 'expo-secure-store';

import type { ChatEvent, Post } from './types';

// EXPO_PUBLIC_API_URL (e.g. a local dev server) overrides the server in app.json.
const DEFAULT_URL: string = process.env.EXPO_PUBLIC_API_URL || ((Constants.expoConfig?.extra?.apiUrl as string) ?? '');

// Secure storage exists on phones only; the web preview just forgets.
const getItem = (k: string) => SecureStore.getItemAsync(k).catch(() => null);
const setItem = (k: string, v: string) => SecureStore.setItemAsync(k, v).catch(() => undefined);
let base = DEFAULT_URL;
let password = '';

export class AuthError extends Error {}

export async function loadSettings() {
  base = (await getItem('server')) || DEFAULT_URL;
  password = (await getItem('pw')) || '';
  return { base, password };
}

export function settings() {
  return { base, password, defaultUrl: DEFAULT_URL };
}

export async function saveSettings(server: string, pw: string) {
  base = server.trim().replace(/\/+$/, '') || DEFAULT_URL;
  password = pw;
  await setItem('server', base);
  await setItem('pw', password);
}

const url = (path: string) => base.replace(/\/+$/, '') + path;
const headers = (extra?: Record<string, string>) => ({
  'content-type': 'application/json',
  'x-app-password': password,
  ...(extra ?? {}),
});

export async function api<T>(path: string, opts: { method?: string; body?: unknown } = {}): Promise<T> {
  const res = await fetch(url(path), {
    method: opts.method ?? 'GET',
    headers: headers(),
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
  });
  if (res.status === 401) throw new AuthError('The app password is missing or wrong. Set it in More.');
  const data = await res.json().catch(() => ({ error: res.statusText }));
  if (!res.ok) throw new Error((data as { error?: string }).error || res.statusText);
  return data as T;
}

export const q = (params: Record<string, string | number>) =>
  '?' + Object.entries(params).map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join('&');

/** POST /api/ask/stream: one JSON event per line, delivered as they arrive. */
export async function streamAsk(body: unknown, onEvent: (ev: ChatEvent) => void): Promise<void> {
  const res = await fetch(url('/api/ask/stream'), { method: 'POST', headers: headers(), body: JSON.stringify(body) });
  if (res.status === 401) throw new AuthError('The app password is missing or wrong. Set it in More.');
  if (!res.ok || !res.body) {
    const d = await res.json().catch(() => ({ error: res.statusText }));
    throw new Error((d as { error?: string }).error || res.statusText);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  let ended = false;
  const take = (line: string) => {
    if (!line.trim()) return;
    const ev = JSON.parse(line) as ChatEvent;
    if (ev.type === 'done' || ev.type === 'error') ended = true;
    onEvent(ev);
  };
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let k: number;
    while ((k = buf.indexOf('\n')) >= 0) {
      take(buf.slice(0, k));
      buf = buf.slice(k + 1);
    }
  }
  take(buf);
  if (!ended) throw new Error('The connection closed before the answer finished. Try again.');
}

/** A PDF straight to S3 with the presigned form the API returned (as the web page does). */
export function sendToStorage(
  post: Post,
  file: { uri: string; name: string; mimeType?: string | null },
  onProgress: (sent: number) => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    Object.entries(post.fields).forEach(([k, v]) => form.append(k, v));
    // React Native's FormData takes a file as {uri, name, type}; it must come last.
    form.append('file', { uri: file.uri, name: file.name, type: 'application/pdf' } as unknown as Blob);
    const x = new XMLHttpRequest();
    x.open('POST', post.url);
    x.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded);
    x.onload = () =>
      x.status >= 200 && x.status < 300
        ? resolve()
        : reject(new Error(`Upload of ${file.name} failed (${x.status}).`));
    x.onerror = () => reject(new Error(`Upload of ${file.name} failed: network error.`));
    x.send(form);
  });
}

export const fmt = (n: number | undefined) => Number(n || 0).toLocaleString();
