// Vehicles: everything in the app (tap one to chat about it). Searching also finds LEMON vehicles
// that aren't in the app yet, each added with one tap, so there's no separate Add page.
import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { FlatList, ScrollView, Text, View } from 'react-native';

import { TopBar } from '@/components/TopBar';
import { VehicleResults } from '@/components/VehicleResults';
import { Empty, ErrorText, Field, Header, Loading, Row } from '@/components/ui';
import { api, fmt, q } from '@/lib/api';
import { useAdding, useVehicleFind } from '@/lib/find';
import { pull, useFresh } from '@/lib/fresh';
import { type Chosen, useApp } from '@/lib/state';
import { c, t } from '@/lib/theme';
import type { Vehicle } from '@/lib/types';

const passages = (v: Vehicle) => `${fmt(v.chunks_indexed)} passages searchable`;

export default function Vehicles() {
  const { choose } = useApp();
  const [text, setText] = useState('');
  const [all, setAll] = useState<Vehicle[] | null>(null);
  const [err, setErr] = useState('');
  const searching = !!text.trim();
  const { found, busy, err: findErr, again } = useVehicleFind(text, 30);
  const load = () => api<{ vehicles: Vehicle[] }>('/api/vehicles' + q({ limit: 1000 }), { timeout: 20_000 })
    .then((r) => { setAll(r.vehicles); setErr(''); })
    .catch((e) => setErr(e.message));
  const adding = useAdding(() => { load(); again(); });
  useEffect(() => { load(); }, []);
  // Back on this screen, back in the app, or swiped down: load again (vehicles finish adding meanwhile).
  const fresh = useFresh(() => (searching ? again() : load()));

  const pick = (v: Chosen) => { choose(v); router.navigate('/'); };
  return (
    <View style={{ flex: 1, backgroundColor: c.canvas }}>
      <TopBar />
      <Header title="vehicles" />
      <View style={{ paddingHorizontal: 16, paddingBottom: 8 }}>
        <Field value={text} onChangeText={setText} placeholder="Find or add: year, make, model, engine" autoCorrect={false}
               clearButtonMode="while-editing" returnKeyType="search" onSubmitEditing={again} />
        {!searching ? <ErrorText>{err}</ErrorText> : null}
      </View>
      {searching ? (
        <ScrollView contentContainerStyle={{ paddingHorizontal: 16, paddingBottom: 24 }} keyboardShouldPersistTaps="handled"
                    keyboardDismissMode="interactive" refreshControl={pull(fresh)}>
          <VehicleResults found={found} busy={busy} err={findErr} adding={adding} onPick={pick} sub={passages} />
        </ScrollView>
      ) : all === null ? <Loading /> : (
        <FlatList
          data={all}
          keyExtractor={(v) => v.vehicle_id}
          renderItem={({ item: v }) => (
            <Row onPress={() => pick({ vehicle_id: v.vehicle_id, label: v.label })}>
              <Text style={t.body}>{v.label}</Text>
              <Text style={t.small}>{passages(v)}</Text>
            </Row>
          )}
          ListEmptyComponent={<Empty>No vehicles yet. Search above to add one from the LEMON manuals.</Empty>}
          ListFooterComponent={all.length ? <Empty>Need another? Search above: anything in the LEMON manuals can be added in one tap.</Empty> : null}
          keyboardShouldPersistTaps="handled"
          keyboardDismissMode="interactive"
          refreshControl={pull(fresh)}
        />
      )}
    </View>
  );
}
