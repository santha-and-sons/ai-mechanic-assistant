// Add vehicles: every vehicle in the LEMON manuals; tick some and they are indexed in the background.
import { useCallback, useEffect, useState } from 'react';
import { FlatList, Pressable, StyleSheet, Text, View } from 'react-native';

import { Btn, Caps, Empty, ErrorText, Field, Status } from '@/components/ui';
import { api, fmt, q } from '@/lib/api';
import { pull, useFresh } from '@/lib/fresh';
import { c, t } from '@/lib/theme';
import type { Job, Vehicle } from '@/lib/types';

const LABEL: Record<string, string> = { indexed: 'Indexed', ready: 'Indexed', queued: 'Queued', indexing: 'Indexing', failed: 'Failed', available: 'Not indexed' };
const MAX = 20;

export default function Add() {
  const [text, setText] = useState('');
  const [rows, setRows] = useState<Vehicle[]>([]);
  const [total, setTotal] = useState(0);
  const [note, setNote] = useState(''); // how loosely the words were read, e.g. a typo corrected
  const [size, setSize] = useState(0);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [jobs, setJobs] = useState<Job[]>([]);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  const search = useCallback(async (query: string) => {
    if (!query.trim()) { setRows([]); setTotal(0); setNote(''); return; }
    try {
      const r = await api<{ total: number; size: number; vehicles: Vehicle[]; note?: string }>('/api/catalogue' + q({ q: query, limit: 200 }));
      setRows(r.vehicles); setTotal(r.total); setSize(r.size); setNote(r.note || ''); setErr('');
    } catch (e) { setErr((e as Error).message); }
  }, []);

  const loadJobs = useCallback(() => api<{ jobs: Job[] }>('/api/catalogue/jobs')
    .then((r) => setJobs(r.jobs))
    .catch((e) => setErr(e.message)), []);
  useEffect(() => { loadJobs(); }, [loadJobs]);
  const going = jobs.some((j) => j.status === 'queued' || j.status === 'indexing');
  useEffect(() => {  // while vehicles are being indexed, look again every few seconds, list and statuses
    if (!going) return;
    const id = setTimeout(() => { loadJobs(); search(text); }, 5000);
    return () => clearTimeout(id);
  }, [jobs, going, loadJobs, search, text]);
  useEffect(() => { const id = setTimeout(() => search(text), 300); return () => clearTimeout(id); }, [text, search]);
  const fresh = useFresh(() => Promise.all([loadJobs(), search(text)]));

  const toggle = (id: string) => setSel((s) => {
    const n = new Set(s);
    if (n.has(id)) n.delete(id); else n.add(id);
    return n;
  });
  const index = async () => {
    try {
      const r = await api<{ jobs: Job[] }>('/api/catalogue/index', { method: 'POST', body: { vehicle_ids: [...sel] } });
      setMsg(`Queued ${r.jobs.filter((j) => j.status === 'queued').length} vehicle(s). They are indexed one at a time.`);
      setSel(new Set()); search(text); loadJobs();
    } catch (e) { setErr((e as Error).message); }
  };

  return (
    <View style={{ flex: 1, backgroundColor: c.canvas }}>
      <View style={{ padding: 16, paddingBottom: 8 }}>
        <Text style={t.small}>
          {`Every vehicle in the LEMON manuals: ${size ? fmt(size) + ' ' : ''}US-market vehicles from 1960 to 2025.`} Tick the ones you need and press
          Index; each is added in the background, usually in a few minutes. Models sold only outside the US (Holden, Prado, Navara…) are not in LEMON: upload their manuals instead.
        </Text>
        <Field style={{ marginTop: 10 }} value={text} onChangeText={setText} placeholder="e.g. 2017 cr-v or ford ranger 2019-2021" autoCorrect={false} clearButtonMode="while-editing" />
        <ErrorText>{err}</ErrorText>
        {sel.size ? (
          <View style={s.bar}>
            <Text style={{ fontWeight: '700', flex: 1 }}>{sel.size} selected</Text>
            <Btn small title="Index selected" onPress={index} disabled={sel.size > MAX} />
            <Btn ghost small title="Clear" onPress={() => setSel(new Set())} />
          </View>
        ) : msg ? <Text style={[t.small, { marginTop: 6 }]}>{msg}</Text> : null}
      </View>
      <FlatList
        data={rows}
        keyExtractor={(v) => v.vehicle_id}
        renderItem={({ item: v }) => {
          const can = v.status === 'available' || v.status === 'failed';
          const on = sel.has(v.vehicle_id);
          return (
            <Pressable onPress={() => can && toggle(v.vehicle_id)} style={[s.row, on && { backgroundColor: c.rowOn }]}>
              <View style={[s.box, on && s.boxOn, !can && { opacity: 0 }]}>{on ? <Text style={{ color: '#fff', fontSize: 12 }}>✓</Text> : null}</View>
              <View style={{ flex: 1 }}>
                <Text style={t.body}>{v.label}</Text>
                {v.status !== 'indexed' && (v.error || v.stage) ? <Text style={t.small}>{v.error || v.stage}</Text> : null}
              </View>
              <Status status={v.status ?? 'available'} label={LABEL[v.status ?? 'available']} />
            </Pressable>
          );
        }}
        ListHeaderComponent={text.trim() ? <Text style={[t.small, { paddingHorizontal: 16, paddingBottom: 4 }]}>{note ? note + ' ' : ''}{total > rows.length ? `Showing ${fmt(rows.length)} of ${fmt(total)}: add a year or model to narrow it down.` : `${fmt(total)} vehicles`}</Text> : undefined}
        ListEmptyComponent={text.trim() ? <Empty>No vehicles match.</Empty> : undefined}
        ListFooterComponent={
          <View style={{ padding: 16 }}>
            <Caps>Indexing</Caps>
            {jobs.length ? jobs.slice(0, 30).map((j) => (
              <View key={j.vehicle_id} style={s.job}>
                <Text style={[t.body, { flex: 1 }]}>{j.label}</Text>
                <View style={{ alignItems: 'flex-end', maxWidth: '45%' }}>
                  <Status status={j.status} label={LABEL[j.status] ?? j.status} />
                  <Text style={[t.small, { textAlign: 'right' }]} numberOfLines={2}>
                    {j.status === 'ready' && j.reused !== undefined ? `${fmt((j.reused ?? 0) + (j.embedded ?? 0))} passages, ${fmt(j.reused)} reused` : j.error || j.stage}
                  </Text>
                </View>
              </View>
            )) : <Text style={[t.small, { marginTop: 6 }]}>Nothing indexed from the catalogue yet.</Text>}
          </View>
        }
        keyboardShouldPersistTaps="handled"
        keyboardDismissMode="interactive"
        refreshControl={pull(fresh)}
      />
    </View>
  );
}

const s = StyleSheet.create({
  bar: { flexDirection: 'row', alignItems: 'center', gap: 8, backgroundColor: c.rowHover, borderWidth: 1, borderColor: '#b9d7f0', padding: 8, marginTop: 8 },
  row: { flexDirection: 'row', alignItems: 'center', gap: 10, paddingHorizontal: 16, paddingVertical: 11, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: c.line },
  box: { width: 20, height: 20, borderWidth: 1, borderColor: c.line, alignItems: 'center', justifyContent: 'center' },
  boxOn: { backgroundColor: c.blue, borderColor: c.blue },
  job: { flexDirection: 'row', gap: 8, paddingVertical: 9, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: c.lineSoft },
});
