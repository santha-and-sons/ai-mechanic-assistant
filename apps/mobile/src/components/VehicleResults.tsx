// What a vehicle search found: your vehicles (tap to start a chat), then vehicles from the manual
// library (LEMON) that aren't in the app yet, each one tap from being added. Used by Ask and Vehicles.
import { MaterialIcons } from '@expo/vector-icons';
import { router } from 'expo-router';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';

import { Cell, ErrorText, Group, Loading } from '@/components/ui';
import { fmt } from '@/lib/api';
import type { Found, useAdding } from '@/lib/find';
import type { Chosen } from '@/lib/state';
import { c } from '@/lib/theme';
import type { Vehicle } from '@/lib/types';

/** A small rounded button: "+ Add", "Open", "Try again". */
function Pill({ title, icon, filled, onPress }: { title: string; icon?: 'add'; filled?: boolean; onPress: () => void }) {
  return (
    <Pressable accessibilityRole="button" onPress={onPress} hitSlop={8}
      style={({ pressed }) => [s.pill, filled && { backgroundColor: c.blue }, pressed && { opacity: 0.6 }]}>
      {icon ? <MaterialIcons name={icon} size={17} color={filled ? '#fff' : c.blue} /> : null}
      <Text style={[s.pillText, filled && { color: '#fff' }]} maxFontSizeMultiplier={1.3}>{title}</Text>
    </Pressable>
  );
}

/** One library vehicle: Add, its progress while it's added, then Open. */
export function LemonRow({ v, adding, onPick, note }: {
  v: Vehicle; adding: ReturnType<typeof useAdding>; onPick: (v: Chosen) => void; note?: string;
}) {
  const { status, stage } = adding.status(v);
  const going = status === 'queued' || status === 'indexing';
  const ready = status === 'ready' || status === 'indexed';
  const open = () => onPick({ vehicle_id: v.vehicle_id, label: v.label });
  return (
    <Cell
      title={v.label}
      onPress={ready ? open : undefined}
      sub={going ? `Adding · ${stage || 'queued'}`
        : status === 'failed' ? <Text style={{ color: c.err }}>{stage || 'Adding failed'}</Text>
        : ready ? 'Ready' : note}
      right={going ? <ActivityIndicator color={c.muted} style={{ marginRight: 8 }} />
        : ready ? <Pill title="Open" filled onPress={open} />
        : <Pill title={status === 'failed' ? 'Try again' : 'Add'} icon={status === 'failed' ? undefined : 'add'} onPress={() => adding.add(v)} />}
    />
  );
}

export function VehicleResults({ found, busy, err, adding, onPick, sub }: {
  found: Found | null; busy: boolean; err: string; adding: ReturnType<typeof useAdding>;
  onPick: (v: Chosen) => void; sub?: (v: Vehicle) => string;
}) {
  const have = found?.vehicles ?? [];
  const lemon = found?.lemon ?? [];
  const more = found && lemon.length && found.total > lemon.length + have.length ? found.total : 0;
  return (
    <View>
      {busy && !found ? <Loading /> : null}
      {err || adding.err ? <View style={{ marginHorizontal: 32 }}><ErrorText>{err || adding.err}</ErrorText></View> : null}
      {found?.note && (have.length || lemon.length) ? <Text style={s.note}>{found.note}</Text> : null}
      <Group title="Your vehicles">
        {have.map((v) => (
          <Cell key={v.vehicle_id} title={v.label} sub={sub?.(v)} chevron onPress={() => onPick({ vehicle_id: v.vehicle_id, label: v.label })} />
        ))}
      </Group>
      {lemon.length ? (
        <Group title="Add a vehicle"
               foot={`Adding takes a few minutes; you can keep using the app.${more ? ` ${fmt(more)} matches: add a year or model to narrow them down.` : ''}`}>
          {lemon.map((v) => <LemonRow key={v.vehicle_id} v={v} adding={adding} onPick={onPick} />)}
        </Group>
      ) : null}
      {found && !busy && !have.length && !lemon.length ? (
        <View style={s.none}>
          <Text style={s.noneText}>No matches</Text>
          <Text style={s.noneSub}>The library has US-market vehicles. For others, upload the manual.</Text>
          <Pressable accessibilityRole="link" onPress={() => router.navigate('/upload')} hitSlop={8}>
            <Text style={s.link}>Upload a manual</Text>
          </Pressable>
        </View>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  pill: { flexDirection: 'row', alignItems: 'center', gap: 2, backgroundColor: c.blueSoft, borderRadius: 16, paddingVertical: 6, paddingHorizontal: 12 },
  pillText: { color: c.blue, fontSize: 15, fontWeight: '600' },
  note: { fontSize: 14, color: c.muted, marginHorizontal: 32, marginTop: 14 },
  none: { alignItems: 'center', marginTop: 40, marginHorizontal: 32, gap: 6 },
  noneText: { fontSize: 20, fontWeight: '600', color: c.text },
  noneSub: { fontSize: 15, color: c.muted, textAlign: 'center' },
  link: { fontSize: 17, color: c.blue, marginTop: 4 },
});
