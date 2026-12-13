// Find the vehicle from its number plate: the box in the middle of a new chat. Typing a year, make
// and model in the bar below still works, and each plate lookup uses one of the month's lookups.
import { MaterialIcons } from '@expo/vector-icons';
import { router } from 'expo-router';
import * as SecureStore from 'expo-secure-store';
import { useEffect, useRef, useState } from 'react';
import { ActionSheetIOS, Platform, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import { Btn, Caps, ErrorText, Loading } from '@/components/ui';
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
  // LEMON vehicles it could be that aren't in the app yet ("match": same make, model and year;
  // "other-years": the same model, other years), each one tap from being added.
  lemon?: (Vehicle & { fit: string; note: string })[];
  lemon_kind?: string;
};

/** Whether the server has plate lookup switched on (it costs a lookup each time, so it can be off). */
export function usePlateLookupOn() {
  return !!useConfig()?.rego_lookup;
}

export function PlateLookup({ onPick, onClose }: { onPick: (v: Chosen) => void; onClose?: () => void }) {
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

  const close = onClose;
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
    setBusy(true); setErr(''); setFound(null);
    SecureStore.setItemAsync('plateState', state).catch(() => {});
    try { setFound(await api<Found>('/api/rego', { method: 'POST', body: { plate: p, state }, timeout: 40_000 })); }
    catch (e) { setErr((e as Error).message); }
    finally { setBusy(false); }
  };

  const v = found?.vehicle;
  const lemon = found?.lemon ?? [];
  const name = v ? [v.year || v.year_range, v.make, v.model].filter(Boolean).join(' ') : '';
  return (
    <View style={[s.box, close && { paddingTop: 28 }]}>
      {close ? (
        <Pressable accessibilityRole="button" accessibilityLabel="Close plate lookup" onPress={close} hitSlop={10} style={s.x}>
          <MaterialIcons name="close" size={20} color={c.muted} />
        </Pressable>
      ) : null}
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
          placeholderTextColor="#c4c4c4"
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

      <View style={s.actions}>
        <Btn title={busy ? 'Looking up…' : 'Look up'} onPress={look} disabled={busy || !plate.trim()} />
      </View>

      {busy ? <Loading /> : null}
      <ErrorText>{err}</ErrorText>

      {v ? (
        <View style={{ marginTop: 12 }}>
          <Text style={[t.body, { fontWeight: '700' }]}>{name}</Text>
          <Text style={t.small}>{[v.engine, v.body].filter(Boolean).join(' · ')}</Text>
          {found!.manuals.map((m) => (
            <Pressable key={m.vehicle_id} style={s.res} onPress={() => onPick({
              vehicle_id: m.vehicle_id, label: m.label, note: m.fit === 'same' ? undefined : m.note,
              registered: m.fit === 'same' ? undefined : `${name}, engine ${v.engine || 'unknown'} (Australian registration)`,
            })}>
              <Text style={[t.body, { flex: 1 }]}>{m.label}</Text>
              <Text style={[s.fit, { color: FIT[m.fit]?.color ?? c.muted }]}>{FIT[m.fit]?.label ?? m.fit}</Text>
              <MaterialIcons name="chevron-right" size={20} color={c.muted} />
            </Pressable>
          ))}
          {lemon.length ? (
            <>
              <Caps style={{ marginTop: 14 }}>{found!.manuals.length ? 'Also in the LEMON manuals' : 'In the LEMON manuals: tap Add'}</Caps>
              {found!.lemon_kind === 'other-years' ? (
                <Text style={[t.small, { marginTop: 2 }]}>{`LEMON has no ${name}; these are the same model in other years.`}</Text>
              ) : null}
              {lemon.map((m) => (
                <LemonRow key={m.vehicle_id} v={m} adding={adding} note={FIT[m.fit]?.label}
                  onPick={() => onPick({
                    vehicle_id: m.vehicle_id, label: m.label, note: m.fit === 'same' ? undefined : m.note,
                    registered: m.fit === 'same' ? undefined : `${name}, engine ${v.engine || 'unknown'} (Australian registration)`,
                  })} />
              ))}
              <ErrorText>{adding.err}</ErrorText>
            </>
          ) : null}
          {!found!.manuals.length && !lemon.length ? (
            <View style={s.none}>
              <Text style={s.noneText}>No manual for this vehicle yet. LEMON has US-market models only.</Text>
              {uploads ? (
                <Pressable accessibilityRole="link" onPress={() => router.navigate('/upload')} hitSlop={8}>
                  <Text style={s.noneLink}>Upload its manual (PDF)</Text>
                </Pressable>
              ) : null}
            </View>
          ) : null}
        </View>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  box: { padding: 12, marginTop: 4, marginBottom: 8 },
  x: { position: 'absolute', top: 8, right: 8, zIndex: 1 },
  plate: { alignSelf: 'center', width: '88%', maxWidth: 340, borderWidth: 3, borderColor: c.chrome, borderRadius: 8,
           backgroundColor: '#fff', paddingTop: 4, paddingBottom: 8, alignItems: 'center',
           shadowColor: '#000', shadowOpacity: 0.12, shadowRadius: 3, shadowOffset: { width: 0, height: 1 } },
  stateBtn: { flexDirection: 'row', alignItems: 'center', paddingLeft: 8 },
  plateState: { fontSize: 13, fontWeight: '800', letterSpacing: 2, color: c.chrome },
  list: { alignSelf: 'center', width: '88%', maxWidth: 340, borderWidth: 1, borderColor: c.line, backgroundColor: '#fff', marginTop: 4 },
  listRow: { paddingVertical: 9, paddingHorizontal: 12 },
  plateText: { fontSize: 38, fontWeight: '800', letterSpacing: 4, color: c.chrome, textAlign: 'center', width: '100%',
               paddingVertical: 0, fontVariant: ['tabular-nums'] },
  actions: { alignSelf: 'center', width: '88%', maxWidth: 340, marginTop: 12 },
  res: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingVertical: 11, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: c.line },
  fit: { fontSize: 12, fontWeight: '700' },
  none: { backgroundColor: c.warnBg, padding: 10, marginTop: 10, gap: 6 },
  noneText: { ...t.small, color: c.warn },
  noneLink: { ...t.small, color: c.blue, fontWeight: '700' },
});
