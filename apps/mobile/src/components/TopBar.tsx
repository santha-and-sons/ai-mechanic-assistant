// The dark strip across the top, as in the web app: brand on the left, the vehicle on the right.
import { ReactNode } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { useApp } from '@/lib/state';
import { c } from '@/lib/theme';

export function TopBar({ right }: { right?: ReactNode }) {
  const insets = useSafeAreaInsets();
  const { vehicle, ready } = useApp();
  return (
    <View style={[s.bar, { paddingTop: insets.top + 6 }]}>
      <Text style={s.brand}>Mechanic Assistant</Text>
      <View style={s.right}>
        {right ?? (
          <Text style={s.veh} numberOfLines={1}>{vehicle && ready ? vehicle.label : 'No vehicle selected'}</Text>
        )}
      </View>
    </View>
  );
}

const s = StyleSheet.create({
  bar: { backgroundColor: c.chrome, paddingHorizontal: 16, paddingBottom: 10, flexDirection: 'row', alignItems: 'center', gap: 12 },
  brand: { color: '#fff', fontSize: 12, letterSpacing: 1, textTransform: 'uppercase' },
  right: { flex: 1, alignItems: 'flex-end' },
  veh: { color: '#bdbdbd', fontSize: 12 },
});
