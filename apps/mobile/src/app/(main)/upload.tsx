// Upload: PDFs only — the vehicle is read from the manual itself. Several PDFs can be one manual
// (a workshop manual in sections), in an order you can change; more sections can be added later.
// Each upload's actions (ask, add sections, delete) are behind a tap, to keep the list plain.
import { MaterialIcons } from '@expo/vector-icons';
import * as DocumentPicker from 'expo-document-picker';
import { router } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ActionSheetIOS, ActivityIndicator, Alert, Platform, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import { MenuButton } from '@/components/Menu';
import { TopBar } from '@/components/TopBar';
import { Btn, Cell, ErrorText, Group, Header } from '@/components/ui';
import { api, fmt, sendToStorage } from '@/lib/api';
import { pull, useFresh } from '@/lib/fresh';
import { useApp } from '@/lib/state';
import { c } from '@/lib/theme';
import type { Post, Upload } from '@/lib/types';

type File = DocumentPicker.DocumentPickerAsset;
const STATUS: Record<string, string> = { waiting: 'Not uploaded', queued: 'Queued', processing: 'Reading', ready: 'Ready', failed: 'Failed', deleting: 'Removing' };
const BUSY = ['queued', 'processing', 'deleting'];
const natural = (a: File, b: File) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });

/** A menu of actions: an action sheet on iPhone, an alert elsewhere. */
function menu(title: string, items: { text: string; destructive?: boolean; onPress: () => void }[]) {
  if (Platform.OS === 'ios') {
    ActionSheetIOS.showActionSheetWithOptions({
      title, options: [...items.map((i) => i.text), 'Cancel'], cancelButtonIndex: items.length,
      destructiveButtonIndex: items.findIndex((i) => i.destructive),
    }, (i) => items[i]?.onPress());
  } else {
    Alert.alert(title, undefined, [...items.map((i) => ({ text: i.text, onPress: i.onPress, style: i.destructive ? 'destructive' as const : 'default' as const })), { text: 'Cancel', style: 'cancel' }]);
  }
}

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
      }, `Added ${files.length} section${files.length > 1 ? 's' : ''}. It's being read again.`);
    }
    if (files.length === 1) return run(() => uploadManual(files), 'Uploaded. It appears below while it’s read.');
    setStaged(files);
  };

  const move = (i: number, d: number) => setStaged((s) => { const n = [...s]; [n[i], n[i + d]] = [n[i + d], n[i]]; return n; });
  const remove = (u: Upload) => Alert.alert('Delete manual?', `“${u.title || u.filename}” will no longer be searchable.`, [
    { text: 'Cancel', style: 'cancel' },
    { text: 'Delete', style: 'destructive', onPress: () => api(`/api/uploads/${u.id}`, { method: 'DELETE' }).then(load).catch((e) => setErr(e.message)) },
  ]);
  const actions = (u: Upload) => menu(u.title || u.filename, [
    ...(u.status === 'ready' ? [{ text: 'Ask about this vehicle', onPress: () => { choose({ vehicle_id: u.vehicle_id, label: u.vehicle_label }); router.navigate('/'); } }] : []),
    ...(['ready', 'failed'].includes(u.status) ? [{ text: 'Add sections (PDFs)', onPress: () => pick(u) }] : []),
    ...(['ready', 'failed', 'waiting'].includes(u.status) ? [{ text: 'Delete', destructive: true, onPress: () => remove(u) }] : []),
  ]);

  return (
    <View style={{ flex: 1, backgroundColor: c.group }}>
      <TopBar bg={c.group} left={<MenuButton />} />
      <ScrollView contentContainerStyle={{ paddingBottom: 40 }} keyboardDismissMode="interactive" refreshControl={pull(fresh)}>
        <Header title="Upload" sub="Add a PDF manual for a vehicle that isn't in the library." />
        <View style={{ paddingHorizontal: 16, marginTop: 8 }}>
          {!staged.length ? <Btn title="Choose PDFs" onPress={() => pick()} /> : null}
          {progress ? <Text style={s.progress}>{progress}</Text> : null}
          <ErrorText>{err}</ErrorText>
        </View>

        {staged.length ? (
          <>
            <View style={s.seg}>
              {([['Sections of one manual', true], ['Separate manuals', false]] as const).map(([label, v]) => (
                <Pressable key={label} onPress={() => setAsOne(v)} style={[s.segBtn, asOne === v && s.segOn]}>
                  <Text style={[s.segText, asOne === v && { fontWeight: '600' }]}>{label}</Text>
                </Pressable>
              ))}
            </View>
            <Group title={`${staged.length} PDFs`}>
              {staged.map((f, i) => (
                <Cell key={f.uri} title={<Text numberOfLines={1}>{asOne ? `${i + 1}. ` : ''}{f.name}</Text>} sub={`${((f.size ?? 0) / 1048576).toFixed(1)} MB`}
                  right={
                    <View style={{ flexDirection: 'row' }}>
                      {asOne ? <Icon name="arrow-upward" label="Move up" onPress={() => move(i, -1)} disabled={!i} /> : null}
                      {asOne ? <Icon name="arrow-downward" label="Move down" onPress={() => move(i, 1)} disabled={i === staged.length - 1} /> : null}
                      <Icon name="close" label="Remove" onPress={() => setStaged(staged.filter((_, j) => j !== i))} />
                    </View>
                  } />
              ))}
            </Group>
            <View style={{ flexDirection: 'row', gap: 12, marginHorizontal: 16, marginTop: 16, alignItems: 'center' }}>
              <View style={{ flex: 1 }}>
                <Btn title="Upload" onPress={() => {
                  const files = [...staged];
                  run(async () => {
                    if (asOne) await uploadManual(files);
                    else for (const f of files) await uploadManual([f]);
                  }, asOne ? `Uploaded ${files.length} sections as one manual.` : `Uploaded ${files.length} manuals.`);
                }} />
              </View>
              <Btn ghost title="Cancel" onPress={() => setStaged([])} />
            </View>
          </>
        ) : null}

        {list.length ? <Group title="Your uploads" foot="Everyone using the app can see uploaded manuals.">
          {list.map((u) => {
            const busy = BUSY.includes(u.status);
            const tone = u.status === 'ready' ? c.ok : u.status === 'failed' ? c.err : busy ? c.warn : c.muted;
            const detail = u.status === 'failed' ? u.error : busy ? u.stage : u.status === 'ready' && u.pages ? `${fmt(u.pages)} pages` : '';
            return (
              <Cell key={u.id} title={<Text numberOfLines={1}>{u.vehicle_label || u.title || u.filename}</Text>} onPress={() => actions(u)}
                sub={<Text numberOfLines={2}><Text style={{ color: tone }}>{STATUS[u.status] ?? u.status}</Text>{detail ? ` · ${detail}` : ''}</Text>}
                right={busy ? <ActivityIndicator color={c.muted} /> : <MaterialIcons name="more-horiz" size={22} color={c.muted} />} />
            );
          })}
        </Group> : <Text style={s.none}>Manuals you upload can be used by everyone in the app.</Text>}
      </ScrollView>
    </View>
  );
}

function Icon({ name, label, onPress, disabled }: { name: keyof typeof MaterialIcons.glyphMap; label: string; onPress: () => void; disabled?: boolean }) {
  return (
    <Pressable accessibilityRole="button" accessibilityLabel={label} onPress={onPress} disabled={disabled} hitSlop={4}
               style={{ width: 34, height: 34, alignItems: 'center', justifyContent: 'center', opacity: disabled ? 0.25 : 1 }}>
      <MaterialIcons name={name} size={20} color={c.blue} />
    </Pressable>
  );
}

const s = StyleSheet.create({
  progress: { fontSize: 15, color: c.muted, marginTop: 10, textAlign: 'center' },
  seg: { flexDirection: 'row', backgroundColor: '#e3e3e8', borderRadius: 9, padding: 2, marginHorizontal: 16, marginTop: 8 },
  segBtn: { flex: 1, paddingVertical: 7, borderRadius: 7, alignItems: 'center' },
  segOn: { backgroundColor: '#fff', shadowColor: '#000', shadowOpacity: 0.1, shadowRadius: 2, shadowOffset: { width: 0, height: 1 } },
  segText: { fontSize: 13, color: c.text },
  none: { fontSize: 13, lineHeight: 18, color: c.muted, textAlign: 'center', marginTop: 4, marginHorizontal: 24 },
});
