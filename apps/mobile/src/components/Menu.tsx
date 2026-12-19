// The menu behind the ☰ button at the top left: everything the bottom tabs used to hold, as a
// panel that slides in from the left. Big rows, so they can be hit with gloves on.
import { MaterialIcons } from '@expo/vector-icons';
import { router, usePathname } from 'expo-router';
import { useEffect, useRef, useState } from 'react';
import { Animated, Modal, Pressable, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { useConfig } from '@/lib/config';
import { useApp } from '@/lib/state';
import { c } from '@/lib/theme';

type Icon = keyof typeof MaterialIcons.glyphMap;
type Item = { label: string; icon: Icon; path: string; go: () => void };

const WIDTH = 300;

/** The ☰ button for the top bar; it owns the menu it opens. */
export function MenuButton() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Pressable accessibilityRole="button" accessibilityLabel="Menu" onPress={() => setOpen(true)} hitSlop={10}
        style={({ pressed }) => [s.btn, pressed && { opacity: 0.4 }]}>
        <MaterialIcons name="menu" size={28} color={c.blue} />
      </Pressable>
      <Menu open={open} onClose={() => setOpen(false)} />
    </>
  );
}

function Menu({ open, onClose }: { open: boolean; onClose: () => void }) {
  const insets = useSafeAreaInsets();
  const { newChat } = useApp();
  const cfg = useConfig();
  const here = usePathname();
  const x = useRef(new Animated.Value(-WIDTH)).current;
  const [shown, setShown] = useState(open);

  useEffect(() => {
    if (open) setShown(true);
    Animated.timing(x, { toValue: open ? 0 : -WIDTH, duration: 200, useNativeDriver: true })
      .start(() => { if (!open) setShown(false); });
  }, [open, x]);

  // Close first, then go: the panel slides away over the new screen.
  const to = (fn: () => void) => () => { onClose(); fn(); };
  const items: Item[] = [
    { label: 'New chat', icon: 'edit-square', path: '/', go: () => { newChat(); router.navigate('/'); } },
    { label: 'Chats', icon: 'history', path: '/history', go: () => router.push('/history') },
    { label: 'Vehicles', icon: 'directions-car', path: '/vehicles', go: () => router.navigate('/vehicles') },
    ...(cfg?.uploads ? [{ label: 'Upload a manual', icon: 'upload-file' as Icon, path: '/upload', go: () => router.navigate('/upload') }] : []),
    { label: 'Settings', icon: 'settings', path: '/more', go: () => router.navigate('/more') },
  ];

  return (
    <Modal visible={shown} transparent animationType="none" onRequestClose={onClose} statusBarTranslucent>
      <Pressable style={s.shade} onPress={onClose} accessibilityLabel="Close menu" accessibilityRole="button">
        <Animated.View style={[s.shadeTint, { opacity: x.interpolate({ inputRange: [-WIDTH, 0], outputRange: [0, 1] }) }]} />
      </Pressable>
      <Animated.View style={[s.panel, { paddingTop: insets.top + 12, paddingBottom: insets.bottom + 12, transform: [{ translateX: x }] }]}
                     accessibilityViewIsModal>
        <View style={s.head}>
          <Text style={s.title}>Mechanic Assistant</Text>
          <Pressable accessibilityRole="button" accessibilityLabel="Close menu" onPress={onClose} hitSlop={10} style={s.close}>
            <MaterialIcons name="close" size={26} color={c.muted} />
          </Pressable>
        </View>
        {items.map((it) => {
          const on = it.path === here && it.path !== '/';
          return (
            <Pressable key={it.label} accessibilityRole="button" accessibilityLabel={it.label} onPress={to(it.go)}
              style={({ pressed }) => [s.row, on && { backgroundColor: c.rowOn }, pressed && { backgroundColor: c.rowHover }]}>
              <MaterialIcons name={it.icon} size={26} color={c.blue} />
              <Text style={s.label} maxFontSizeMultiplier={1.4}>{it.label}</Text>
            </Pressable>
          );
        })}
      </Animated.View>
    </Modal>
  );
}

const s = StyleSheet.create({
  btn: { width: 44, height: 44, alignItems: 'center', justifyContent: 'center' },
  shade: { ...StyleSheet.absoluteFillObject },
  shadeTint: { ...StyleSheet.absoluteFillObject, backgroundColor: 'rgba(0,0,0,0.3)' },
  panel: { position: 'absolute', top: 0, bottom: 0, left: 0, width: WIDTH, backgroundColor: c.canvas, paddingHorizontal: 12,
           shadowColor: '#000', shadowOpacity: 0.15, shadowRadius: 16, shadowOffset: { width: 2, height: 0 } },
  head: { flexDirection: 'row', alignItems: 'center', paddingLeft: 8, marginBottom: 12 },
  title: { flex: 1, fontSize: 22, fontWeight: '700', color: c.text },
  close: { width: 44, height: 44, alignItems: 'center', justifyContent: 'center' },
  row: { flexDirection: 'row', alignItems: 'center', gap: 16, minHeight: 60, paddingHorizontal: 12, borderRadius: 12 },
  label: { fontSize: 19, color: c.text },
});
