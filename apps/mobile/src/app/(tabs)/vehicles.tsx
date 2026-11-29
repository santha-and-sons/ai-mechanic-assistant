// Vehicles in the app: pick one to ask about it; Add vehicles for anything else in LEMON.
import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { FlatList, Text, View } from 'react-native';

import { TopBar } from '@/components/TopBar';
import { Btn, Empty, ErrorText, Field, Header, Loading, Row } from '@/components/ui';
import { api, fmt, q } from '@/lib/api';
import { useApp } from '@/lib/state';
import { c, t } from '@/lib/theme';
import type { Vehicle } from '@/lib/types';

export default function Vehicles() {
  const { choose } = useApp();
  const [text, setText] = useState('');
  const [rows, setRows] = useState<Vehicle[] | null>(null);
  const [err, setErr] = useState('');

  useEffect(() => {
    const id = setTimeout(() => {
      api<{ vehicles: Vehicle[] }>('/api/vehicles' + q({ q: text, limit: 1000 }))
        .then((r) => { setRows(r.vehicles); setErr(''); })
        .catch((e) => setErr(e.message));
    }, 250);
    return () => clearTimeout(id);
  }, [text]);

  return (
    <View style={{ flex: 1, backgroundColor: c.canvas }}>
      <TopBar />
      <Header title="vehicles" sub="Pick a vehicle to ask about it." right={<Btn ghost title="+ Add" onPress={() => router.push('/add')} />} />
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
        />
      )}
    </View>
  );
}
