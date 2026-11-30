// Manual: browse the chosen vehicle's manual like folders, or find pages by title; a page
// opens in the reader, which scrolls on through the manual.
import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { FlatList, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import { TopBar } from '@/components/TopBar';
import { Btn, Empty, ErrorText, Field, Header, Loading, Row } from '@/components/ui';
import { api, fmt, q } from '@/lib/api';
import { setReader, useApp } from '@/lib/state';
import { c, t } from '@/lib/theme';

type Toc = {
  total: number;
  folders: { path: string; title: string; count: number }[];
  pages: { path: string; key: string; title: string; trail?: string; other_trim: boolean }[];
};

type Item = { id: string; folder?: Toc['folders'][number]; page?: Toc['pages'][number] };

const dec = (s: string) => { try { return decodeURIComponent(s); } catch { return s; } };

export default function Manual() {
  const { vehicle, ready } = useApp();
  if (!vehicle || !ready) {
    return (
      <View style={{ flex: 1, backgroundColor: c.canvas }}>
        <TopBar />
        <Header title="manual" />
        <Empty>Choose the vehicle you are working on first.</Empty>
        <View style={{ alignItems: 'center' }}><Btn title="Choose a vehicle" onPress={() => router.navigate('/')} /></View>
      </View>
    );
  }
  return <Browse key={vehicle.vehicle_id} vehicle={vehicle} />;
}

function Browse({ vehicle }: { vehicle: { vehicle_id: string; label: string } }) {
  const [prefix, setPrefix] = useState('');
  const [text, setText] = useState('');
  const [toc, setToc] = useState<Toc | null>(null);
  const [err, setErr] = useState('');

  useEffect(() => {
    const id = setTimeout(() => {
      api<Toc>('/api/toc' + q({ vehicle_id: vehicle.vehicle_id, prefix, q: text.trim() }))
        .then((r) => { setToc(r); setErr(''); })
        .catch((e) => setErr(e.message));
    }, text ? 300 : 0);
    return () => clearTimeout(id);
  }, [vehicle, prefix, text]);

  const crumbs = prefix.split('/').filter(Boolean);
  const open = (key: string) => {
    setReader({ vehicle, ref: { key } });
    router.push('/reader');
  };
  const items: Item[] = toc ? [
    ...toc.folders.map((f) => ({ id: 'f' + f.path, folder: f })),
    ...toc.pages.map((p) => ({ id: 'p' + p.key + p.path, page: p })),
  ] : [];

  return (
    <View style={{ flex: 1, backgroundColor: c.canvas }}>
      <TopBar />
      <Header title="manual" sub={vehicle.label} />
      <View style={{ paddingHorizontal: 16 }}>
        <Field value={text} onChangeText={setText} placeholder="Find a page by title, e.g. thermostat" autoCorrect={false} clearButtonMode="while-editing" />
        {!text ? (
          <ScrollView horizontal showsHorizontalScrollIndicator={false} style={s.crumbs}>
            <Pressable onPress={() => setPrefix('')}><Text style={s.crumb}>Home</Text></Pressable>
            {crumbs.map((seg, i) => (
              <Pressable key={i} onPress={() => setPrefix(crumbs.slice(0, i + 1).join('/') + '/')}>
                <Text style={s.crumb}> / {dec(seg)}</Text>
              </Pressable>
            ))}
          </ScrollView>
        ) : null}
        <ErrorText>{err}</ErrorText>
      </View>
      {!toc ? <Loading /> : (
        <FlatList
          data={items}
          keyExtractor={(x) => x.id}
          renderItem={({ item: { folder, page } }) => folder ? (
            <Row onPress={() => setPrefix(folder.path)} style={s.item}>
              <Text style={[t.body, { flex: 1 }]}>▸  {folder.title}</Text>
              <Text style={t.small}>{fmt(folder.count)}</Text>
            </Row>
          ) : page ? (
            <Row onPress={() => open(page.key)}>
              <Text style={t.body}>{page.title}{page.other_trim ? <Text style={s.tag}>  OTHER TRIM</Text> : null}</Text>
              {text && page.trail ? <Text style={t.small} numberOfLines={2} ellipsizeMode="head">{page.trail}</Text> : null}
            </Row>
          ) : null}
          ListEmptyComponent={<Empty>Nothing here.</Empty>}
          keyboardShouldPersistTaps="handled"
        />
      )}
    </View>
  );
}

const s = StyleSheet.create({
  crumbs: { marginTop: 8, marginBottom: 4 },
  crumb: { color: c.blue, fontSize: 13 },
  item: { flexDirection: 'row', alignItems: 'center' },
  tag: { fontSize: 10, color: c.warn },
});
