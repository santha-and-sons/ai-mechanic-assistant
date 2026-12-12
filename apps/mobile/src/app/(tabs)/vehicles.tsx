// Vehicles in the app: tap one to chat about it; + Add for anything else in LEMON.
import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { FlatList, Text, View } from 'react-native';

import { TopBar } from '@/components/TopBar';
import { Btn, Empty, ErrorText, Field, Header, Loading, Row } from '@/components/ui';
import { api, fmt, q } from '@/lib/api';
import { pull, useFresh } from '@/lib/fresh';
import { useApp } from '@/lib/state';
import { c, t } from '@/lib/theme';
import type { Vehicle } from '@/lib/types';

export default function Vehicles() {
  const { choose } = useApp();
  const [text, setText] = useState('');
  const [rows, setRows] = useState<Vehicle[] | null>(null);
  const [err, setErr] = useState('');

  const load = () => api<{ vehicles: Vehicle[] }>('/api/vehicles' + q({ q: text, limit: 1000 }))
    .then((r) => { setRows(r.vehicles); setErr(''); })
    .catch((e) => setErr(e.message));
  const fresh = useFresh(load);  // vehicles finish indexing while you are elsewhere

  useEffect(() => {
    const id = setTimeout(load, 250);
    return () => clearTimeout(id);
  }, [text]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <View style={{ flex: 1, backgroundColor: c.canvas }}>
      <TopBar />
      <Header title="vehicles" right={<Btn boxed title="+ Add" onPress={() => router.push('/add')} />} />
      <View style={{ paddingHorizontal: 16, paddingBottom: 8 }}>
        <Field value={text} onChangeText={setText} placeholder="Search by year, make, model or engine" autoCorrect={false} clearButtonMode="while-editing" />
        <ErrorText>{err}</ErrorText>
      </View>
      {rows === null ? <Loading /> : (
        <FlatList
          data={rows}
          keyExtractor={(v) => v.vehicle_id}
          renderItem={({ item: v }) => (
            <Row onPress={() => { choose({ vehicle_id: v.vehicle_id, label: v.label }); router.navigate('/'); }}>
              <Text style={t.body}>{v.label}</Text>
              <Text style={t.small}>{fmt(v.chunks_indexed)} passages searchable</Text>
            </Row>
          )}
          ListEmptyComponent={<Empty>No vehicles match. Add one from the LEMON catalogue with + Add.</Empty>}
          keyboardShouldPersistTaps="handled"
          keyboardDismissMode="interactive"
          refreshControl={pull(fresh)}
        />
      )}
    </View>
  );
}
