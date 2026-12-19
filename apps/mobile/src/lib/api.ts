// The Mechanic Assistant API (the same one the web app uses), from the phone.
// After Sign in with Apple the server's session token is kept in the device's secure storage.
// Developer mode (simulator, or before Apple sign-in is set up) uses the web app's password instead.
import Constants from 'expo-constants';
// Expo's fetch streams response bodies (answers arrive as they are written); React Native's does not.
import { fetch } from 'expo/fetch';
import * as SecureStore from 'expo-secure-store';

import type { ChatEvent, Post } from './types';

// EXPO_PUBLIC_API_URL (e.g. a local dev server) overrides the server in app.json.
const BASE: string = process.env.EXPO_PUBLIC_API_URL || ((Constants.expoConfig?.extra?.apiUrl as string) ?? '');

// Secure storage exists on phones only; the web preview just forgets.
const getItem = (k: string) => SecureStore.getItemAsync(k).catch(() => null);
let session = '';
let devPassword = '';
let signedOut: (() => void) | undefined;

/** Not signed in, or the sign-in ran out. */
export class AuthError extends Error {}
/** Signed in with Apple, but not on the approved list. */
export class NotInvited extends Error {
  constructor(public email: string) { super(`${email || 'This Apple ID'} is not approved yet.`); }
}

export async function loadSettings() {
  session = (await getItem('session')) || '';
  devPassword = (await getItem('devpw')) || '';
  await SecureStore.deleteItemAsync('pw').catch(() => undefined); // the old password setting, no longer used
  return { base: BASE, session, devPassword };
}

export function settings() {
  return { base: BASE, session, devPassword };
}

export const signedIn = () => !!(session || devPassword);

/** Developer mode: the app password. Empty clears it. */
export async function setDevPassword(pw: string) {
  devPassword = pw;
  if (pw) await SecureStore.setItemAsync('devpw', pw).catch(() => undefined);
  else await SecureStore.deleteItemAsync('devpw').catch(() => undefined);
}

export async function setSession(token: string) {
  session = token;
  if (token) await SecureStore.setItemAsync('session', token).catch(() => undefined);
  else await SecureStore.deleteItemAsync('session').catch(() => undefined);
}

/** Called when the server stops taking this phone's sign-in (signed out, expired, removed). */
export function onSignedOut(fn: () => void) {
  signedOut = fn;
}

export async function signOut() {
  await setSession('');
  await setDevPassword('');
  signedOut?.();
}

const url = (path: string) => BASE.replace(/\/+$/, '') + path;
const headers = (): Record<string, string> => ({
  'content-type': 'application/json',
  ...(session ? { authorization: `Bearer ${session}` } : devPassword ? { 'x-app-password': devPassword } : {}),
});

/** Throws AuthError / NotInvited for a sign-in the server will not take (and leaves the app). */
async function checkAuth(res: Response) {
  if (res.status !== 401 && res.status !== 403) return;
  const d = (await res.json().catch(() => ({}))) as { error?: string; not_invited?: boolean; email?: string };
  if (res.status === 403 && !d.not_invited) throw new Error(d.error || res.statusText);
  const had = signedIn();
  if (had) { await setSession(''); await setDevPassword(''); }
  const err = d.not_invited ? new NotInvited(d.email || '') : new AuthError(d.error || 'Please sign in.');
  if (had) signedOut?.();
  throw err;
}

/** fetch, with "no connection" said in words a person can act on instead of the network library's text. */
async function send(input: string, init: Parameters<typeof fetch>[1]) {
  try {
    return await fetch(input, init);
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e;
    throw new Error("Couldn't reach the server. Check your internet connection and try again.");
  }
}

/** The server answered with an error status. */
export class HttpError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

/** timeout (ms): give up and throw TimeoutError, e.g. so a search can be asked again. */
export class TimeoutError extends Error {}

export async function api<T>(path: string, opts: { method?: string; body?: unknown; timeout?: number } = {}): Promise<T> {
  const ctl = opts.timeout ? new AbortController() : undefined;
  const timer = ctl ? setTimeout(() => ctl.abort(), opts.timeout) : undefined;
  try {
    const res = await send(url(path), {
      method: opts.method ?? 'GET',
      headers: headers(),
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
      signal: ctl?.signal,
    });
    await checkAuth(res as unknown as Response);
    const data = await res.json().catch(() => ({ error: res.statusText }));
    if (!res.ok) throw new HttpError(res.status, (data as { error?: string }).error || res.statusText);
    return data as T;
  } catch (e) {
    if (ctl?.signal.aborted) throw new TimeoutError('The server is taking too long. Try again.');
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

/** A sign-in problem: asking again won't help. */
export const isAuthError = (e: unknown) => e instanceof AuthError || e instanceof NotInvited;

export const q = (params: Record<string, string | number>) =>
  '?' + Object.entries(params).map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join('&');

/** POST /api/ask/stream: one JSON event per line, delivered as they arrive. signal: Stop (throws AbortError). */
export async function streamAsk(body: unknown, onEvent: (ev: ChatEvent) => void, signal?: AbortSignal): Promise<void> {
  const res = await send(url('/api/ask/stream'), { method: 'POST', headers: headers(), body: JSON.stringify(body), signal });
  await checkAuth(res as unknown as Response);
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
