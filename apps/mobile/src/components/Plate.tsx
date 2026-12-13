// Find the vehicle from its number plate: a card on the new-chat screen, under the search field.
// Each plate lookup uses one of the month's lookups. What it finds: the manuals in the app, then the
// manual library's matches that can be added in one tap.
import { MaterialIcons } from '@expo/vector-icons';
import { router } from 'expo-router';
import * as SecureStore from 'expo-secure-store';
import { useEffect, useRef, useState } from 'react';
import { ActionSheetIOS, ActivityIndicator, Platform, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import { Btn, Cell, ErrorText, Group } from '@/components/ui';
import { LemonRow } from '@/components/VehicleResults';
import { api } from '@/lib/api';
import { useConfig } from '@/lib/config';
import { useAdding } from '@/lib/find';
import type { Chosen } from '@/lib/state';
import { c, t } from '@/lib/theme';
import type { Vehicle } from '@/lib/types';

const STATES = ['NSW', 'VIC', 'QLD', 'WA', 'SA', 'TAS', 'ACT', 'NT'] as const;
const FIT: Record<string, { label: string; color: string }> = {
  same: { label: 'Same engine', color: c.ok },
  'engine-unknown': { label: 'Check engine', color: c.warn },
  'engine-differs': { label: 'Different engine', color: c.err },
};

type Found = {
  vehicle: { make: string; model: string; year: string; year_range?: string; description: string; engine: string;
             body: string; plate: string; state: string };
  manuals: { vehicle_id: string; label: string; fit: string; note: string }[];
  // Library (LEMON) vehicles it could be that aren't in the app yet ("match": same make, model and
  // year; "other-years": the same model, other years), each one tap from being added.
  lemon?: (Vehicle & { fit: string; note: string })[];
  lemon_kind?: string;
};

/** Whether the server has plate lookup switched on (it costs a lookup each time, so it can be off). */
export function usePlateLookupOn() {
  return !!useConfig()?.rego_lookup;
}

export function PlateLookup({ onPick, onFound }: { onPick: (v: Chosen) => void; onFound?: () => void }) {
  const [plate, setPlate] = useState('');
  const typed = useRef('');  // what's in the box now: Return can come before the last letter's re-render
  const [state, setState] = useState<string>('NSW');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [found, setFound] = useState<Found | null>(null);
  const input = useRef<TextInput>(null);
  const uploads = !!useConfig()?.uploads;
  const adding = useAdding();

  useEffect(() => {
    SecureStore.getItemAsync('plateState').then((st) => st && setState(st)).catch(() => {});
  }, []);

  const [listOpen, setListOpen] = useState(false);  // Android: the states as a list under the plate
  const setPicked = (st: string) => { setState(st); setFound(null); setErr(''); setListOpen(false); };
  const pickState = () => {
    if (Platform.OS !== 'ios') { setListOpen((o) => !o); return; }
    ActionSheetIOS.showActionSheetWithOptions(
      { title: 'State or territory', options: [...STATES, 'Cancel'], cancelButtonIndex: STATES.length },
      (i) => { if (i < STATES.length) setPicked(STATES[i]); });
  };

  const look = async () => {
    const p = typed.current.replace(/[^a-z0-9]/gi, '').toUpperCase();
    if (!p) { input.current?.focus(); return; }
    input.current?.blur();
    setBusy(true); setErr(''); setFound(null);
    SecureStore.setItemAsync('plateState', state).catch(() => {});
    try { setFound(await api<Found>('/api/rego', { method: 'POST', body: { plate: p, state }, timeout: 40_000 })); onFound?.(); }
    catch (e) { setErr((e as Error).message); }
    finally { setBusy(false); }
  };

  const v = found?.vehicle;
  const lemon = found?.lemon ?? [];
  const name = v ? [v.year || v.year_range, v.make, v.model].filter(Boolean).join(' ') : '';
  const pick = (m: { vehicle_id: string; label: string; fit: string; note: string }) => onPick({
    vehicle_id: m.vehicle_id, label: m.label, note: m.fit === 'same' ? undefined : m.note,
    registered: m.fit === 'same' ? undefined : `${name}, engine ${v?.engine || 'unknown'} (Australian registration)`,
  });
  return (
    <View>
      <View style={s.wrap}>
        <Text style={s.label}>NUMBER PLATE</Text>
        <View style={s.card}>
          <Pressable onPress={() => input.current?.focus()} style={s.plate} accessibilityLabel="Number plate">
            <Pressable accessibilityRole="button" accessibilityLabel={`State: ${state}. Change state`} onPress={pickState} hitSlop={8} style={s.stateBtn}>
              <Text style={s.plateState}>{state}</Text>
              <MaterialIcons name="arrow-drop-down" size={18} color={c.chrome} />
            </Pressable>
            <TextInput
              ref={input}
              value={plate}
              onChangeText={(x) => { typed.current = x.toUpperCase().replace(/[^A-Z0-9 ]/g, '').slice(0, 9); setPlate(typed.current); setFound(null); setErr(''); }}
              placeholder="ABC123"
              placeholderTextColor="#c4c4c7"
              autoCapitalize="characters"
              autoCorrect={false}
              autoComplete="off"
              textContentType="none"
              returnKeyType="search"
              onSubmitEditing={look}
              style={s.plateText}
            />
          </Pressable>
          {listOpen ? (
            <View style={s.list}>
              {STATES.map((st) => (
                <Pressable key={st} onPress={() => setPicked(st)} style={[s.listRow, st === state && { backgroundColor: c.rowOn }]}>
                  <Text style={t.body}>{st}</Text>
                </Pressable>
              ))}
            </View>
          ) : null}
          {plate.trim() ? (
            <View style={{ marginTop: 14 }}>
              {busy ? <ActivityIndicator color={c.muted} style={{ height: 48 }} /> : <Btn title="Look up" onPress={look} />}
            </View>
          ) : null}
        </View>
        {err ? <ErrorText>{err}</ErrorText> : null}
      </View>

      {v ? (
        <>
          <View style={s.found}>
            <Text style={s.foundName}>{name}</Text>
            {v.engine || v.body ? <Text style={s.foundSub}>{[v.engine, v.body].filter(Boolean).join(' · ')}</Text> : null}
          </View>
          <Group title="Ready to use">
            {found!.manuals.map((m) => (
              <Cell key={m.vehicle_id} title={m.label} chevron onPress={() => pick(m)}
                    sub={<Text style={{ color: FIT[m.fit]?.color ?? c.muted }}>{FIT[m.fit]?.label ?? m.fit}</Text>} />
            ))}
          </Group>
          {lemon.length ? (
            <Group title="Add a vehicle"
                   foot={(found!.lemon_kind === 'other-years' ? `The library has no ${name}; these are the same model in other years. ` : '')
                         + 'Adding takes a few minutes.'}>
              {lemon.map((m) => (
                <LemonRow key={m.vehicle_id} v={m} adding={adding} note={FIT[m.fit]?.label} onPick={() => pick(m)} />
              ))}
            </Group>
          ) : null}
          {adding.err ? <View style={{ marginHorizontal: 32 }}><ErrorText>{adding.err}</ErrorText></View> : null}
          {!found!.manuals.length && !lemon.length ? (
            <View style={s.none}>
              <Text style={s.noneText}>No manual for this vehicle yet. The library has US-market vehicles only.</Text>
              {uploads ? (
                <Pressable accessibilityRole="link" onPress={() => router.navigate('/upload')} hitSlop={8}>
                  <Text style={s.noneLink}>Upload its manual</Text>
                </Pressable>
              ) : null}
            </View>
          ) : null}
        </>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  wrap: { marginHorizontal: 16, marginTop: 22 },
  label: { fontSize: 13, color: c.muted, marginLeft: 16, marginBottom: 6, letterSpacing: 0.2 },
  card: { backgroundColor: '#fff', borderRadius: 12, padding: 16 },
  plate: { alignSelf: 'center', width: '100%', maxWidth: 340, borderWidth: 3, borderColor: c.chrome, borderRadius: 10,
           backgroundColor: '#fff', paddingTop: 4, paddingBottom: 8, alignItems: 'center' },
  stateBtn: { flexDirection: 'row', alignItems: 'center', paddingLeft: 8 },
  plateState: { fontSize: 13, fontWeight: '800', letterSpacing: 2, color: c.chrome },
  list: { alignSelf: 'center', width: '100%', maxWidth: 340, borderWidth: 1, borderColor: c.line, borderRadius: 10, backgroundColor: '#fff', marginTop: 4 },
  listRow: { paddingVertical: 9, paddingHorizontal: 12 },
  plateText: { fontSize: 38, fontWeight: '800', letterSpacing: 4, color: c.chrome, textAlign: 'center', width: '100%',
               paddingVertical: 0, fontVariant: ['tabular-nums'] },
  found: { marginHorizontal: 32, marginTop: 22 },
  foundName: { fontSize: 22, fontWeight: '700', color: c.text },
  foundSub: { fontSize: 15, color: c.muted, marginTop: 2 },
  none: { backgroundColor: c.warnBg, borderRadius: 12, padding: 14, marginHorizontal: 16, marginTop: 14, gap: 8 },
  noneText: { fontSize: 15, color: c.warn },
  noneLink: { fontSize: 15, color: c.blue, fontWeight: '600' },
});
