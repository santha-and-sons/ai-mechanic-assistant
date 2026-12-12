// Upload: PDFs only — the vehicle is read from the manual itself. Several PDFs can be one manual
// (a workshop manual in sections), in an order you can change; more sections can be added later.
import * as DocumentPicker from 'expo-document-picker';
import { router } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { Alert, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import { TopBar } from '@/components/TopBar';
import { Btn, Caps, ErrorText, Header, Status } from '@/components/ui';
import { api, fmt, sendToStorage } from '@/lib/api';
import { pull, useFresh } from '@/lib/fresh';
import { useApp } from '@/lib/state';
import { c, t } from '@/lib/theme';
import type { Post, Upload } from '@/lib/types';

type File = DocumentPicker.DocumentPickerAsset;
const STATUS: Record<string, string> = { waiting: 'Not uploaded', queued: 'Queued', processing: 'Processing', ready: 'Ready', failed: 'Failed', deleting: 'Removing' };
const BUSY = ['queued', 'processing', 'deleting'];
const natural = (a: File, b: File) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });

export default function UploadScreen() {
  const { choose } = useApp();
  const [list, setList] = useState<Upload[]>([]);
  const [staged, setStaged] = useState<File[]>([]);
  const [asOne, setAsOne] = useState(true);
  const [progress, setProgress] = useState('');
  const [err, setErr] = useState('');
  const load = useCallback(() => api<{ uploads: Upload[] }>('/api/uploads')
    .then((r) => { setList(r.uploads); setErr(''); })
    .catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {  // while a manual is being read, look again every few seconds
    if (!list.some((u) => BUSY.includes(u.status))) return;
    const id = setTimeout(load, 4000);
    return () => clearTimeout(id);
  }, [list, load]);
  const fresh = useFresh(load);

  const sendAll = async (posts: Post[], files: File[]) => {
    const total = files.reduce((a, f) => a + (f.size ?? 0), 0) || 1;
    let before = 0;
    for (let i = 0; i < files.length; i++) {
      await sendToStorage(posts[i], files[i], (sent) =>
        setProgress(`Uploading${files.length > 1 ? ` ${i + 1} of ${files.length}` : ''}… ${Math.round((100 * (before + sent)) / total)}%`));
      before += files[i].size ?? 0;
    }
  };
  const parts = (files: File[]) => files.map((f) => ({ filename: f.name, size: f.size ?? 1 }));

  const uploadManual = async (files: File[]) => {
    const r = await api<{ upload: Upload; posts: Post[] }>('/api/uploads', { method: 'POST', body: { parts: parts(files) } });
    await sendAll(r.posts, files);
    await api(`/api/uploads/${r.upload.id}/process`, { method: 'POST' });
  };

  const run = async (fn: () => Promise<void>, done: string) => {
    setErr(''); setProgress('Starting…'); setStaged([]);
    try { await fn(); setProgress(done); load(); }
    catch (e) { setErr((e as Error).message); setProgress(''); }
  };

  const pick = async (more?: Upload) => {
    const r = await DocumentPicker.getDocumentAsync({ type: 'application/pdf', multiple: true, copyToCacheDirectory: true });
    if (r.canceled || !r.assets.length) return;
    const files = [...r.assets].sort(natural);
    if (more) {
      return run(async () => {
        const res = await api<{ upload: Upload; posts: Post[] }>(`/api/uploads/${more.id}/parts`, { method: 'POST', body: { parts: parts(files) } });
        await sendAll(res.posts, files);
        await api(`/api/uploads/${more.id}/process`, { method: 'POST' });
      }, `Added ${files.length} section(s) to "${more.title}". It is read again in the background.`);
    }
    if (files.length === 1) return run(() => uploadManual(files), `Uploaded ${files[0].name}. The vehicle and progress appear below.`);
    setStaged(files);
  };

  const move = (i: number, d: number) => setStaged((s) => { const n = [...s]; [n[i], n[i + d]] = [n[i + d], n[i]]; return n; });
  const remove = (u: Upload) => Alert.alert('Remove manual', `Remove "${u.title}" from the index? Its pages will no longer be searchable.`, [
    { text: 'Cancel', style: 'cancel' },
    { text: 'Remove', style: 'destructive', onPress: () => api(`/api/uploads/${u.id}`, { method: 'DELETE' }).then(load).catch((e) => setErr(e.message)) },
  ]);

  return (
    <View style={{ flex: 1, backgroundColor: c.canvas }}>
      <TopBar />
      <ScrollView contentContainerStyle={{ paddingBottom: 30 }} keyboardDismissMode="interactive" refreshControl={pull(fresh)}>
        <Header title="upload" sub="Add your own PDF manuals. The vehicle is read from the manual itself; scanned PDFs are read with text recognition. Everyone using the app can see them." />
        <View style={{ paddingHorizontal: 16 }}>
          <Pressable onPress={() => pick()} style={s.drop}>
            <Text style={{ fontSize: 26, color: c.blue }}>⇪</Text>
            <Text style={t.body}>Choose PDF manuals</Text>
            <Text style={[t.small, { textAlign: 'center' }]}>A manual in several PDFs (one per section) can be chosen together.</Text>
          </Pressable>
          {staged.length ? (
            <View style={s.stage}>
              <Text style={{ fontWeight: '700' }}>{staged.length} PDFs</Text>
              <View style={s.seg}>
                {[['Sections of one manual', true], ['Separate manuals', false]].map(([label, v]) => (
                  <Pressable key={String(label)} onPress={() => setAsOne(v as boolean)} style={[s.segBtn, asOne === v && s.segOn]}>
                    <Text style={[{ fontSize: 13 }, asOne === v && { color: '#fff' }]}>{label as string}</Text>
                  </Pressable>
                ))}
              </View>
              {staged.map((f, i) => (
                <View key={f.uri} style={s.file}>
                  <Text style={{ flex: 1, fontSize: 13 }} numberOfLines={1}>{i + 1}. {f.name}</Text>
                  <Text style={t.small}>{((f.size ?? 0) / 1048576).toFixed(1)} MB</Text>
                  <Btn ghost small title="▲" onPress={() => move(i, -1)} disabled={!i} />
                  <Btn ghost small title="▼" onPress={() => move(i, 1)} disabled={i === staged.length - 1} />
                  <Btn ghost small title="✕" onPress={() => setStaged(staged.filter((_, j) => j !== i))} />
                </View>
              ))}
              <View style={{ flexDirection: 'row', gap: 8, marginTop: 8 }}>
                <Btn title="Upload" onPress={() => {
                  const files = [...staged];
                  run(async () => {
                    if (asOne) await uploadManual(files);
                    else for (const f of files) await uploadManual([f]);
                  }, asOne ? `Uploaded ${files.length} sections as one manual.` : `Uploaded ${files.length} manuals.`);
                }} />
                <Btn ghost title="Cancel" onPress={() => setStaged([])} />
              </View>
            </View>
          ) : null}
          {progress ? <Text style={[t.small, { marginTop: 8 }]}>{progress}</Text> : null}
          <ErrorText>{err}</ErrorText>
          <Caps style={{ marginTop: 16, marginBottom: 4 }}>Uploaded manuals</Caps>
          {list.length ? list.map((u) => {
            const d = u.detected ?? {};
            const how = d.matched === 'catalogue' ? 'matched to the catalogue' : d.matched === 'new' ? 'added as a new vehicle' : d.matched === 'filename' ? 'named after the file' : '';
            return (
              <View key={u.id} style={s.up}>
                <Text style={t.body}>{u.title || u.filename}</Text>
                <Text style={t.small}>{u.parts?.length > 1 ? `${u.parts.length} PDFs · ` : ''}{(u.size / 1048576).toFixed(1)} MB{u.pages ? ` · ${fmt(u.pages)} pages` : ''}</Text>
                <Text style={[t.small, { color: c.text, marginTop: 4 }]}>{u.vehicle_label || 'Vehicle: read from the PDF…'}</Text>
                {how || d.evidence ? <Text style={t.small}>{how}{d.evidence ? ` · “${d.evidence}”` : ''}</Text> : null}
                <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6, marginTop: 4, flexWrap: 'wrap' }}>
                  <Status status={u.status} label={STATUS[u.status] ?? u.status} />
                  <Text style={[t.small, { flex: 1 }]} numberOfLines={2}>{u.status === 'failed' ? u.error : BUSY.includes(u.status) ? u.stage : u.status === 'ready' ? `${fmt(u.chunks)} passages` : ''}</Text>
                </View>
                <View style={{ flexDirection: 'row', gap: 4 }}>
                  {u.status === 'ready' ? <Btn ghost small title="Ask" onPress={() => { choose({ vehicle_id: u.vehicle_id, label: u.vehicle_label }); router.navigate('/'); }} /> : null}
                  {['ready', 'failed'].includes(u.status) ? <Btn ghost small title="Add sections" onPress={() => pick(u)} /> : null}
                  {['ready', 'failed', 'waiting'].includes(u.status) ? <Btn ghost small title="Delete" onPress={() => remove(u)} /> : null}
                </View>
              </View>
            );
          }) : <Text style={t.small}>No uploaded manuals yet.</Text>}
        </View>
      </ScrollView>
    </View>
  );
}

const s = StyleSheet.create({
  drop: { borderWidth: 2, borderStyle: 'dashed', borderColor: c.line, backgroundColor: c.paper, padding: 22, alignItems: 'center', gap: 4 },
  stage: { borderWidth: 1, borderColor: '#b9d7f0', backgroundColor: c.rowHover, padding: 10, marginTop: 10, gap: 4 },
  seg: { flexDirection: 'row', marginVertical: 6 },
  segBtn: { borderWidth: 1, borderColor: c.blue, paddingHorizontal: 10, paddingVertical: 6 },
  segOn: { backgroundColor: c.blue },
  file: { flexDirection: 'row', alignItems: 'center', gap: 2 },
  up: { paddingVertical: 10, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: c.line },
});
