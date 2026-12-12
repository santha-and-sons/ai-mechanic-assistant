// AirPods mode's strip above the chat box: what it is doing, what it heard, and buttons for when
// the phone is in hand (Talk, Back, Repeat, Next, Stop). Nothing shows while the mode is off.
import { MaterialIcons } from '@expo/vector-icons';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { useAirpods, type Phase } from '@/lib/airpods';
import { c } from '@/lib/theme';

const LABEL: Record<Phase, string> = {
  off: '',
  starting: 'Starting AirPods mode…',
  listening: 'Listening…',
  thinking: 'Checking the manual…',
  speaking: 'Speaking',
  waiting: 'Say "mechanic" and your question',
  paused: 'Paused',
};

export function AirpodsBar() {
  const v = useAirpods();
  if (!v.available || (v.phase === 'off' && !v.note)) return null;
  if (v.phase === 'off') return <Text style={s.note}>{v.note}</Text>;
  const label = v.phase === 'speaking' && v.step ? `Speaking · part ${v.step.i} of ${v.step.n}` : LABEL[v.phase];
  const live = v.phase === 'listening' || v.phase === 'speaking';
  return (
    <View style={s.bar} accessibilityLiveRegion="polite">
      <View style={s.top}>
        <MaterialIcons name={v.phase === 'listening' ? 'mic' : v.phase === 'paused' ? 'pause-circle-outline' : 'headset'} size={18}
                       color={live ? c.blue : c.muted} />
        <Text style={s.label} numberOfLines={1}>{label}</Text>
        <Pressable accessibilityRole="button" accessibilityLabel="Stop AirPods mode" onPress={v.stop} hitSlop={8} style={s.x}>
          <MaterialIcons name="close" size={18} color={c.muted} />
        </Pressable>
      </View>
      {v.heard && (v.phase === 'listening' || v.phase === 'thinking') ? <Text style={s.heard} numberOfLines={3}>“{v.heard}”</Text> : null}
      {v.note ? <Text style={s.small}>{v.note}</Text> : null}
      <View style={s.row}>
        {v.phase === 'paused' ? <Btn icon="play-arrow" label="Resume" onPress={v.resume} /> : <Btn icon="mic" label="Talk" onPress={() => v.tap('talk')} />}
        {v.canStep ? (
          <>
            <Btn icon="skip-previous" label="Back" onPress={() => v.tap('back')} />
            <Btn icon="replay" label="Repeat" onPress={() => v.tap('repeat')} />
            <Btn icon="skip-next" label="Next" onPress={() => v.tap('next')} />
          </>
        ) : null}
      </View>
    </View>
  );
}

function Btn({ icon, label, onPress }: { icon: keyof typeof MaterialIcons.glyphMap; label: string; onPress: () => void }) {
  return (
    <Pressable accessibilityRole="button" accessibilityLabel={label} onPress={onPress}
      style={({ pressed }) => [s.btn, pressed && { backgroundColor: '#e8f1fa' }]}>
      <MaterialIcons name={icon} size={18} color={c.blue} />
      <Text style={s.btnText}>{label}</Text>
    </Pressable>
  );
}

const s = StyleSheet.create({
  bar: { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: c.line, backgroundColor: '#f7fafd', paddingHorizontal: 12, paddingVertical: 8, gap: 6 },
  top: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  label: { flex: 1, fontSize: 14, fontWeight: '600', color: c.text },
  x: { padding: 2 },
  heard: { fontSize: 15, color: c.text, fontStyle: 'italic' },
  small: { fontSize: 12, color: c.warn },
  note: { fontSize: 13, color: c.warn, backgroundColor: c.warnBg, padding: 8 },
  row: { flexDirection: 'row', gap: 8, flexWrap: 'wrap' },
  btn: { flexDirection: 'row', alignItems: 'center', gap: 4, borderWidth: 1, borderColor: c.blue, paddingHorizontal: 10, paddingVertical: 6 },
  btnText: { color: c.blue, fontWeight: '700', fontSize: 13 },
});
