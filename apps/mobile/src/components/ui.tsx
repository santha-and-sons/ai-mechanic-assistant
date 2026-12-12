// Small shared pieces in the web app's flat, square style.
import { ReactNode, Ref } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, TextInput, TextInputProps, View, ViewStyle } from 'react-native';

import { c, t } from '@/lib/theme';

export function Btn({ title, onPress, ghost, boxed, disabled, small }: {
  title: string; onPress: () => void; ghost?: boolean; boxed?: boolean; disabled?: boolean; small?: boolean;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      disabled={disabled}
      style={({ pressed }) => [
        ghost ? s.ghost : boxed ? s.boxed : s.btn,
        small && { paddingVertical: 4, paddingHorizontal: 8 },
        disabled && (ghost ? { opacity: 0.4 } : { backgroundColor: '#9fbfdc' }),
        pressed && (ghost ? null : boxed ? { backgroundColor: c.rowHover } : { backgroundColor: c.blueHover }),
      ]}>
      <Text style={ghost || boxed ? s.ghostText : s.btnText}>{title}</Text>
    </Pressable>
  );
}

export function Field(props: TextInputProps & { ref?: Ref<TextInput> }) {
  // No AutoFill suggestions unless a field asks for them (the password field does).
  return <TextInput placeholderTextColor={c.muted} autoComplete="off" textContentType="none" {...props} style={[s.field, props.style]} />;
}

export function Caps({ children, style }: { children: ReactNode; style?: object }) {
  return <Text style={[t.caps, style]}>{children}</Text>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <Text style={[t.small, { padding: 16, textAlign: 'center' }]}>{children}</Text>;
}

export function ErrorText({ children }: { children: ReactNode }) {
  return children ? <Text style={{ color: c.err, marginVertical: 8 }}>{children}</Text> : null;
}

export function Loading() {
  return <ActivityIndicator color={c.blue} style={{ margin: 20 }} />;
}

export function Status({ status, label }: { status: string; label?: string }) {
  const tone = status === 'indexed' || status === 'ready' ? c.ok : status === 'failed' ? c.err : status === 'available' ? c.muted : c.warn;
  return <Text style={{ color: tone, fontSize: 13 }}>{label ?? status}</Text>;
}

export function Row({ children, onPress, style }: { children: ReactNode; onPress?: () => void; style?: ViewStyle }) {
  return (
    <Pressable onPress={onPress} disabled={!onPress} style={({ pressed }) => [s.row, pressed && { backgroundColor: c.rowHover }, style]}>
      {children}
    </Pressable>
  );
}

export function Header({ title, sub, right }: { title: string; sub?: string; right?: ReactNode }) {
  return (
    <View style={s.header}>
      <View style={{ flex: 1 }}>
        {/* Already large: with the biggest text sizes it would break mid-word ("vehicle / s"). */}
        <Text style={t.h1} maxFontSizeMultiplier={1.4} numberOfLines={1} adjustsFontSizeToFit>{title}</Text>
        {sub ? <Text style={[t.small, { marginTop: 2 }]}>{sub}</Text> : null}
      </View>
      {right}
    </View>
  );
}

const s = StyleSheet.create({
  btn: { backgroundColor: c.blue, paddingVertical: 9, paddingHorizontal: 16, alignItems: 'center', justifyContent: 'center' },
  btnText: { color: '#fff', fontSize: 12, letterSpacing: 0.8, textTransform: 'uppercase', fontWeight: '600' },
  ghost: { paddingVertical: 6, paddingHorizontal: 6 },
  boxed: { borderWidth: 1, borderColor: c.blue, backgroundColor: '#fff', paddingVertical: 8, paddingHorizontal: 14 },
  ghostText: { color: c.blue, fontSize: 12, letterSpacing: 0.8, textTransform: 'uppercase', fontWeight: '600' },
  // letterSpacing 0 spelled out: iOS reuses text boxes, and one that was the plate box keeps its wide spacing otherwise.
  field: { borderWidth: 1, borderColor: c.line, backgroundColor: '#fff', paddingHorizontal: 10, paddingVertical: 9, fontSize: 15, color: c.text, letterSpacing: 0 },
  row: { paddingVertical: 12, paddingHorizontal: 16, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: c.line, backgroundColor: '#fff' },
  header: { flexDirection: 'row', alignItems: 'center', paddingHorizontal: 16, paddingTop: 12, paddingBottom: 8, gap: 8 },
});
