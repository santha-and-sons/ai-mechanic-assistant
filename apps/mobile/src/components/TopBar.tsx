// The bar across the top, iPhone style: buttons on the left and right, an optional title in the middle
// (the Ask screen puts Chats, the vehicle and New chat there; other screens only need the space).
import { MaterialIcons } from '@expo/vector-icons';
import { ReactNode } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { c } from '@/lib/theme';

export function TopBar({ title, left, right, bg = c.canvas, line }: {
  title?: string; left?: ReactNode; right?: ReactNode; bg?: string; line?: boolean;
}) {
  const insets = useSafeAreaInsets();
  return (
    // Whole points only (inset rounded, the line drawn over the bar rather than under it): a bar
    // 0.33 pt taller leaves everything below at fractional positions, and far down a long chat iOS
    // then draws a paragraph a hair shorter than its text and drops the last line.
    <View style={[s.bar, { paddingTop: Math.ceil(insets.top) + 2, backgroundColor: bg }]}>
      <View style={[s.side, { justifyContent: 'flex-start' }]}>{left}</View>
      {/* Only a label: with very large text it would push the bar's buttons off, so it grows a little at most. */}
      <Text style={s.title} maxFontSizeMultiplier={1.2} numberOfLines={1}>{title ?? ''}</Text>
      <View style={[s.side, { justifyContent: 'flex-end' }]}>{right}</View>
      {line ? <View style={s.line} /> : null}
    </View>
  );
}

/** An icon button for the top bar, e.g. New chat. */
export function BarIcon({ name, label, onPress }: { name: keyof typeof MaterialIcons.glyphMap; label: string; onPress: () => void }) {
  return (
    <Pressable accessibilityRole="button" accessibilityLabel={label} onPress={onPress} hitSlop={8}
      style={({ pressed }) => [s.icon, pressed && { opacity: 0.4 }]}>
      <MaterialIcons name={name} size={24} color={c.blue} />
    </Pressable>
  );
}

const s = StyleSheet.create({
  bar: { paddingHorizontal: 8, paddingBottom: 4, flexDirection: 'row', alignItems: 'center' },
  line: { position: 'absolute', left: 0, right: 0, bottom: 0, height: StyleSheet.hairlineWidth, backgroundColor: c.line },
  side: { width: 88, minHeight: 40, flexDirection: 'row', alignItems: 'center', gap: 2 },
  title: { flex: 1, textAlign: 'center', fontSize: 17, lineHeight: 22, fontWeight: '600', color: c.text },
  icon: { width: 40, height: 40, alignItems: 'center', justifyContent: 'center' },
});
