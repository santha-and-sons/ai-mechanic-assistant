// The dark strip across the top: the brand on the left, whatever the screen puts on the right
// (the Ask screen puts the vehicle, Chats and New chat there; other screens put nothing).
import { MaterialIcons } from '@expo/vector-icons';
import { ReactNode } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { c } from '@/lib/theme';

export function TopBar({ right }: { right?: ReactNode }) {
  const insets = useSafeAreaInsets();
  return (
    <View style={[s.bar, { paddingTop: insets.top + 6 }]}>
      {/* Only a label: with very large text it would push the bar's buttons off, so it grows a little at most. */}
      <Text style={s.brand} maxFontSizeMultiplier={1.3} numberOfLines={1}>Mechanic Assistant</Text>
      <View style={s.right}>{right}</View>
    </View>
  );
}

/** An icon button for the top bar, e.g. New chat; `active` shows it switched on (AirPods mode). */
export function BarIcon({ name, label, onPress, active }:
  { name: keyof typeof MaterialIcons.glyphMap; label: string; onPress: () => void; active?: boolean }) {
  return (
    <Pressable accessibilityRole="button" accessibilityLabel={label} onPress={onPress} hitSlop={8}
      style={({ pressed }) => [s.icon, active && { backgroundColor: c.blue }, pressed && { backgroundColor: '#3a3a3a' }]}>
      <MaterialIcons name={name} size={22} color="#fff" />
    </Pressable>
  );
}

const s = StyleSheet.create({
  bar: { backgroundColor: c.chrome, paddingLeft: 16, paddingRight: 10, paddingBottom: 6, flexDirection: 'row', alignItems: 'center', gap: 12 },
  brand: { color: '#fff', fontSize: 12, letterSpacing: 1, textTransform: 'uppercase' },
  // the same height on every tab, with or without icons
  right: { flex: 1, minHeight: 34, flexDirection: 'row', alignItems: 'center', justifyContent: 'flex-end', gap: 4 },
  icon: { width: 34, height: 34, alignItems: 'center', justifyContent: 'center' },
});
