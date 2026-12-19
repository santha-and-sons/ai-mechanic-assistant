// Vehicles: everything in the app (tap one to chat about it). Searching also finds library (LEMON)
// vehicles that aren't in the app yet, each added with one tap, so there's no separate Add page.
import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { ScrollView, Text, View } from 'react-native';

import { Mic } from '@/components/Mic';
import { MenuButton } from '@/components/Menu';
import { TopBar } from '@/components/TopBar';
import { VehicleResults } from '@/components/VehicleResults';
import { Cell, ErrorText, Group, Header, Loading, SearchField } from '@/components/ui';
import { api, q } from '@/lib/api';
import { useAdding, useVehicleFind } from '@/lib/find';
import { pull, useFresh } from '@/lib/fresh';
import { type Chosen, useApp } from '@/lib/state';
import { c, t } from '@/lib/theme';
import type { Vehicle } from '@/lib/types';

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
    <View style={{ flex: 1, backgroundColor: c.group }}>
      <TopBar bg={c.group} left={<MenuButton />} />
      <ScrollView contentContainerStyle={{ paddingBottom: 40 }} keyboardShouldPersistTaps="handled"
                  keyboardDismissMode="interactive" refreshControl={pull(fresh)}>
        <Header title="Vehicles" />
        <View style={{ paddingHorizontal: 16 }}>
          <SearchField value={text} onChangeText={setText} placeholder="Find or add a vehicle" onSubmitEditing={again}
                       right={<Mic onText={setText} />} accessibilityLabel="Find or add a vehicle" />
        </View>
        {searching ? <VehicleResults found={found} busy={busy} err={findErr} adding={adding} onPick={pick} />
          : all === null ? (err ? <View style={{ marginHorizontal: 32 }}><ErrorText>{err}</ErrorText></View> : <Loading />) : (
            <>
              <Group title={`In the app · ${all.length}`} foot="To add another, search for it above.">
                {all.map((v) => <Cell key={v.vehicle_id} title={v.label} chevron onPress={() => pick({ vehicle_id: v.vehicle_id, label: v.label })} />)}
              </Group>
              {!all.length ? <Text style={[t.small, { textAlign: 'center', marginTop: 24 }]}>No vehicles yet. Search above to add one.</Text> : null}
            </>
          )}
      </ScrollView>
    </View>
  );
}
