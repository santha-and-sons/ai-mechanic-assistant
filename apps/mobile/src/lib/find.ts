// Finding a vehicle from what someone types, and adding LEMON vehicles in one tap.
//
// One request per search (/api/find: the vehicles in the app and the LEMON ones that can be added),
// typed words waited on briefly, answers that arrive after a newer search ignored (a slow answer for
// "cam" can no longer replace the one for "camry"), slow or dropped calls tried again, and answers
// remembered so going back to earlier words shows them at once.
import { useCallback, useEffect, useRef, useState } from 'react';

import { api, HttpError, isAuthError, q } from './api';
import type { Job, Vehicle } from './types';

export type Found = { vehicles: Vehicle[]; lemon: Vehicle[]; total: number; note: string };

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
const keyOf = (text: string) => text.trim().toLowerCase().replace(/\s+/g, ' ');
const remembered = new Map<string, Found>();  // shared by the Ask and Vehicles screens
const GOING = new Set(['queued', 'indexing']);

let oldServer = false;  // a server from before /api/find: ask its two searches instead

async function findOn(key: string, limit: number): Promise<Found> {
  if (!oldServer) {
    try { return await api<Found>('/api/find' + q({ q: key, limit }), { timeout: 15_000 }); }
    catch (e) { if (!(e instanceof HttpError && e.status === 404)) throw e; oldServer = true; }
  }
  const [h, m] = await Promise.all([
    api<{ vehicles: Vehicle[] }>('/api/vehicles' + q({ q: key, limit }), { timeout: 15_000 }),
    api<{ vehicles: Vehicle[]; total: number; note?: string }>('/api/catalogue' + q({ q: key, limit: limit * 2 }), { timeout: 15_000 })
      .catch(() => ({ vehicles: [] as Vehicle[], total: 0, note: '' })),
  ]);
  const ids = new Set(h.vehicles.map((v) => v.vehicle_id));
  const lemon = m.vehicles.filter((v) => !ids.has(v.vehicle_id) && v.status !== 'indexed').slice(0, limit);
  return { vehicles: h.vehicles, lemon, total: m.total, note: m.note || '' };
}

export function useVehicleFind(text: string, limit = 12) {
  const [found, setFound] = useState<Found | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const seq = useRef(0);

  const run = useCallback(async (words: string) => {
    const key = keyOf(words);
    const id = ++seq.current;
    if (!key) { setFound(null); setBusy(false); setErr(''); return; }
    const memo = remembered.get(`${limit}|${key}`);
    if (memo) setFound(memo);  // at once; the fresh answer follows
    setBusy(true);
    for (let i = 0; ; i++) {
      try {
        const r = await findOn(key, limit);
        remembered.set(`${limit}|${key}`, r);
        if (id === seq.current) { setFound(r); setErr(''); }
        break;
      } catch (e) {
        if (id !== seq.current) return;
        if (i < 2 && !isAuthError(e)) { await wait(500 * (i + 1)); if (id !== seq.current) return; continue; }
        setErr((e as Error).message);
        break;
      }
    }
    if (id === seq.current) setBusy(false);
  }, [limit]);

  useEffect(() => {
    const t = setTimeout(() => run(text), keyOf(text) ? 180 : 0);
    return () => clearTimeout(t);
  }, [text, run]);

  const again = useCallback(() => run(text), [run, text]);
  // Some being added (here or by someone else): look again every few seconds until they're in.
  const adding = !!found?.lemon.some((v) => GOING.has(v.status ?? ''));
  useEffect(() => {
    if (!adding || busy) return;
    const t = setTimeout(again, 5000);
    return () => clearTimeout(t);
  }, [adding, busy, again, found]);
  return { found, busy, err, again };
}

/** Adding LEMON vehicles: add(id) queues it; status(v) is its progress, checked every few seconds
 *  while any is being added; onReady runs when one is ready to use. */
export function useAdding(onReady?: () => void) {
  const [jobs, setJobs] = useState<Record<string, Job>>({});
  const [err, setErr] = useState('');
  const ready = useRef(onReady);
  useEffect(() => { ready.current = onReady; });

  const add = useCallback(async (v: Vehicle) => {
    setErr('');
    setJobs((j) => ({ ...j, [v.vehicle_id]: { vehicle_id: v.vehicle_id, label: v.label, status: 'queued', updated: '' } }));
    try {
      const r = await api<{ jobs: Job[] }>('/api/catalogue/index', { method: 'POST', body: { vehicle_ids: [v.vehicle_id] }, timeout: 20_000 });
      setJobs((j) => ({ ...j, ...Object.fromEntries(r.jobs.map((x) => [x.vehicle_id, x])) }));
    } catch (e) {
      setJobs((j) => { const n = { ...j }; delete n[v.vehicle_id]; return n; });
      setErr((e as Error).message);
    }
  }, []);

  const going = Object.values(jobs).some((j) => GOING.has(j.status));
  useEffect(() => {
    if (!going) return;
    const t = setTimeout(async () => {
      try {
        const r = await api<{ jobs: Job[] }>('/api/catalogue/jobs', { timeout: 15_000 });
        setJobs((j) => {
          const n = { ...j };
          let done = false;
          for (const x of r.jobs) if (n[x.vehicle_id]) { done ||= GOING.has(n[x.vehicle_id].status) && x.status === 'ready'; n[x.vehicle_id] = x; }
          if (done) setTimeout(() => ready.current?.(), 0);
          return n;
        });
      } catch { /* checked again next time */ }
    }, 5000);
    return () => clearTimeout(t);
  }, [jobs, going]);

  /** This session's progress for v if it was added here, else what the server said. */
  const status = (v: Vehicle) => {
    const j = jobs[v.vehicle_id];
    return { status: j?.status ?? v.status ?? 'available', stage: j ? j.stage || j.error : v.stage || v.error };
  };
  return { add, status, err };
}
