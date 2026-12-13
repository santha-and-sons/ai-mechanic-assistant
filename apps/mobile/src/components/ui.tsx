// Small shared pieces in an iPhone style: rounded buttons, grouped lists, a search field.
import { MaterialIcons } from '@expo/vector-icons';
import { Children, Fragment, ReactNode, Ref } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, TextInput, TextInputProps, View, ViewStyle } from 'react-native';

import { c, t } from '@/lib/theme';

const ALL = 100000;  // see AnswerText: a line limit always sent, so a reused text box can't keep an old one

export function Btn({ title, onPress, ghost, boxed, disabled, small }: {
  title: string; onPress: () => void; ghost?: boolean; boxed?: boolean; disabled?: boolean; small?: boolean;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      disabled={disabled}
      hitSlop={small ? 6 : 0}
      style={({ pressed }) => [
        ghost ? s.ghost : boxed ? s.boxed : s.btn,
        small && !ghost && s.small,
        disabled && { opacity: 0.4 },
        pressed && { opacity: 0.6 },
      ]}>
      <Text style={[ghost || boxed ? s.ghostText : s.btnText, small && { fontSize: 15 }]} maxFontSizeMultiplier={1.4}>{title}</Text>
    </Pressable>
  );
}

export function Field(props: TextInputProps & { ref?: Ref<TextInput> }) {
  // No AutoFill suggestions unless a field asks for them (the password field does).
  return <TextInput placeholderTextColor={c.muted} autoComplete="off" textContentType="none" {...props} style={[s.field, props.style]} />;
}

/** A rounded search field with a magnifying glass, and whatever goes on its right (e.g. the mic). */
export function SearchField({ right, ...props }: TextInputProps & { right?: ReactNode; ref?: Ref<TextInput> }) {
  return (
    <View style={s.search}>
      <MaterialIcons name="search" size={20} color={c.muted} />
      <TextInput placeholderTextColor={c.muted} autoComplete="off" textContentType="none" autoCorrect={false}
                 clearButtonMode="while-editing" returnKeyType="search" {...props} style={s.searchText} />
      {right}
    </View>
  );
}

export function Caps({ children, style }: { children: ReactNode; style?: object }) {
  return <Text style={[t.caps, style]}>{children}</Text>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <Text style={[t.small, { padding: 16, textAlign: 'center' }]}>{children}</Text>;
}

export function ErrorText({ children }: { children: ReactNode }) {
  return children ? <Text style={{ color: c.err, marginVertical: 8, fontSize: 14, lineHeight: 19 }}>{children}</Text> : null;
}

export function Loading() {
  return <ActivityIndicator color={c.muted} style={{ margin: 20 }} />;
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

/** An iPhone large title, with an optional line under it. */
export function Header({ title, sub, right }: { title: string; sub?: string; right?: ReactNode }) {
  return (
    <View style={s.header}>
      <View style={{ flex: 1 }}>
        {/* Already large: with the biggest text sizes it would break mid-word ("Vehicle / s"). */}
        <Text style={t.h1} maxFontSizeMultiplier={1.3} numberOfLines={1} adjustsFontSizeToFit>{title}</Text>
        {sub ? <Text style={[t.small, { marginTop: 2, fontSize: 15 }]}>{sub}</Text> : null}
      </View>
      {right}
    </View>
  );
}

/** A rounded group of rows with thin lines between them, like the Settings app; optional words above and below. */
export function Group({ title, foot, children, style }: { title?: string; foot?: ReactNode; children?: ReactNode; style?: ViewStyle }) {
  const rows = Children.toArray(children).filter(Boolean);
  if (!rows.length && !foot) return null;
  return (
    <View style={[s.groupWrap, style]}>
      {title ? <Text style={s.groupTitle}>{title}</Text> : null}
      {rows.length ? (
        <View style={s.group}>
          {rows.map((r, i) => <Fragment key={i}>{i ? <View style={s.sep} /> : null}{r}</Fragment>)}
        </View>
      ) : null}
      {foot ? <Text style={s.groupFoot}>{foot}</Text> : null}
    </View>
  );
}

/** One row of a Group: a title, an optional line under it, and whatever goes on the right (a chevron when tappable). */
export function Cell({ title, sub, right, onPress, chevron, titleStyle, disabled }: {
  title: ReactNode; sub?: ReactNode; right?: ReactNode; onPress?: () => void; chevron?: boolean; titleStyle?: object; disabled?: boolean;
}) {
  return (
    <Pressable onPress={onPress} disabled={!onPress || disabled}
               style={({ pressed }) => [s.cell, pressed && { backgroundColor: c.rowHover }]}>
      <View style={{ flex: 1 }}>
        <Text style={[s.cellTitle, titleStyle]} numberOfLines={ALL}>{title}</Text>
        {sub ? <Text style={s.cellSub} numberOfLines={ALL}>{sub}</Text> : null}
      </View>
      {right}
      {chevron ? <MaterialIcons name="chevron-right" size={22} color="#c4c4c7" /> : null}
    </Pressable>
  );
}

const s = StyleSheet.create({
  btn: { backgroundColor: c.blue, borderRadius: 12, paddingVertical: 13, paddingHorizontal: 20, alignItems: 'center', justifyContent: 'center' },
  small: { borderRadius: 16, paddingVertical: 6, paddingHorizontal: 14 },
  btnText: { color: '#fff', fontSize: 17, fontWeight: '600' },
  ghost: { paddingVertical: 6, paddingHorizontal: 6 },
  boxed: { backgroundColor: c.blueSoft, borderRadius: 16, paddingVertical: 6, paddingHorizontal: 14 },
  ghostText: { color: c.blue, fontSize: 17, fontWeight: '500' },
  // letterSpacing 0 spelled out: iOS reuses text boxes, and one that was the plate box keeps its wide spacing otherwise.
  field: { backgroundColor: c.fill, borderRadius: 10, paddingHorizontal: 12, paddingVertical: 10, fontSize: 17, color: c.text, letterSpacing: 0 },
  search: { flexDirection: 'row', alignItems: 'center', gap: 6, backgroundColor: '#e3e3e8', borderRadius: 10, paddingLeft: 8, minHeight: 40 },
  searchText: { flex: 1, fontSize: 17, color: c.text, paddingVertical: 8, letterSpacing: 0 },
  row: { paddingVertical: 12, paddingHorizontal: 16, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: c.lineSoft, backgroundColor: '#fff' },
  header: { flexDirection: 'row', alignItems: 'flex-end', paddingHorizontal: 16, paddingTop: 8, paddingBottom: 10, gap: 8 },
  groupWrap: { marginHorizontal: 16, marginTop: 22 },
  groupTitle: { fontSize: 13, color: c.muted, marginLeft: 16, marginBottom: 6, textTransform: 'uppercase', letterSpacing: 0.2 },
  group: { backgroundColor: '#fff', borderRadius: 12, overflow: 'hidden' },
  groupFoot: { fontSize: 13, color: c.muted, marginHorizontal: 16, marginTop: 6, lineHeight: 18 },
  sep: { height: StyleSheet.hairlineWidth, backgroundColor: c.line, marginLeft: 16 },
  cell: { flexDirection: 'row', alignItems: 'center', gap: 10, minHeight: 48, paddingVertical: 10, paddingLeft: 16, paddingRight: 10, backgroundColor: '#fff' },
  cellTitle: { fontSize: 17, color: c.text },
  cellSub: { fontSize: 14, color: c.muted, marginTop: 2 },
});
