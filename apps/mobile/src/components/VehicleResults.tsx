// What a vehicle search found: the vehicles in the app (tap to start a chat), then LEMON vehicles
// that aren't yet, each one tap from being added. Used by Ask and Vehicles.
import { MaterialIcons } from '@expo/vector-icons';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { Btn, Caps, ErrorText, Loading, Status } from '@/components/ui';
import { fmt } from '@/lib/api';
import type { Found, useAdding } from '@/lib/find';
import type { Chosen } from '@/lib/state';
import { c, t } from '@/lib/theme';
import type { Vehicle } from '@/lib/types';

/** One LEMON vehicle: Add, its progress while it's added, then Open. */
export function LemonRow({ v, adding, onPick, note }: {
  v: Vehicle; adding: ReturnType<typeof useAdding>; onPick: (v: Chosen) => void; note?: string;
}) {
  const { status, stage } = adding.status(v);
  const going = status === 'queued' || status === 'indexing';
  const ready = status === 'ready' || status === 'indexed';
  return (
    <Pressable style={s.row} disabled={!ready} onPress={() => onPick({ vehicle_id: v.vehicle_id, label: v.label })}>
      <View style={{ flex: 1 }}>
        <Text style={t.body}>{v.label}</Text>
        {going ? <Text style={t.small}>{stage || 'Queued'} · usually a few minutes</Text>
          : status === 'failed' ? <Text style={[t.small, { color: c.err }]} numberOfLines={2}>{stage || 'Adding failed'}</Text>
          : note ? <Text style={t.small}>{note}</Text> : null}
      </View>
      {going ? <Status status="indexing" label="Adding…" />
        : ready ? <Btn small title="Open" onPress={() => onPick({ vehicle_id: v.vehicle_id, label: v.label })} />
        : <Btn small title={status === 'failed' ? 'Try again' : 'Add'} onPress={() => adding.add(v)} />}
    </Pressable>
  );
}

export function VehicleResults({ found, busy, err, adding, onPick, sub }: {
  found: Found | null; busy: boolean; err: string; adding: ReturnType<typeof useAdding>;
  onPick: (v: Chosen) => void; sub?: (v: Vehicle) => string;
}) {
  const have = found?.vehicles ?? [];
  const lemon = found?.lemon ?? [];
  return (
    <View>
      {busy && !found ? <Loading /> : null}
      <ErrorText>{err || adding.err}</ErrorText>
      {have.length ? <Caps style={s.sect}>In the app</Caps> : null}
      {have.map((v) => (
        <Pressable key={v.vehicle_id} onPress={() => onPick({ vehicle_id: v.vehicle_id, label: v.label })}
                   style={({ pressed }) => [s.row, pressed && { backgroundColor: c.rowHover }]}>
          <View style={{ flex: 1 }}>
            <Text style={t.body}>{v.label}</Text>
            {sub ? <Text style={t.small}>{sub(v)}</Text> : null}
          </View>
          <MaterialIcons name="chevron-right" size={20} color={c.muted} />
        </Pressable>
      ))}
      {lemon.length ? <Caps style={s.sect}>Add from the LEMON manuals</Caps> : null}
      {lemon.length && found?.note ? <Text style={[t.small, { marginBottom: 4 }]}>{found.note}</Text> : null}
      {lemon.map((v) => <LemonRow key={v.vehicle_id} v={v} adding={adding} onPick={onPick} />)}
      {found && found.total > lemon.length + have.length && lemon.length ? (
        <Text style={[t.small, { marginTop: 8 }]}>{`${fmt(found.total)} LEMON matches: add a year, model or engine to narrow it down.`}</Text>
      ) : null}
      {found && !busy && !have.length && !lemon.length ? (
        <Text style={[t.small, { marginTop: 12 }]}>No vehicle matches. LEMON has US-market models; for others, upload the manual in Upload.</Text>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  sect: { marginTop: 18, marginBottom: 4 },
  row: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingVertical: 11, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: c.line },
});
