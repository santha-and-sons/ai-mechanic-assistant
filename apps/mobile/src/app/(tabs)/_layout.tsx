import { MaterialIcons } from '@expo/vector-icons';
import { Tabs } from 'expo-router';
import type { ColorValue } from 'react-native';

import { c } from '@/lib/theme';

type Icon = keyof typeof MaterialIcons.glyphMap;
function icon(name: Icon) {
  return function TabIcon({ color, size }: { color: ColorValue; size: number }) {
    return <MaterialIcons name={name} color={color as string} size={size} />;
  };
}

export default function TabLayout() {
  return (
    <Tabs
      screenOptions={{
        headerShown: false,
        tabBarStyle: { backgroundColor: c.nav, borderTopColor: c.nav },
        tabBarActiveTintColor: '#fff',
        tabBarInactiveTintColor: '#a8a8a8',
        tabBarLabelStyle: { fontSize: 10, letterSpacing: 0.6, textTransform: 'uppercase' },
      }}>
      <Tabs.Screen name="index" options={{ title: 'Ask', tabBarIcon: icon('chat-bubble-outline') }} />
      <Tabs.Screen name="vehicles" options={{ title: 'Vehicles', tabBarIcon: icon('directions-car') }} />
      <Tabs.Screen name="manual" options={{ title: 'Manual', tabBarIcon: icon('menu-book') }} />
      <Tabs.Screen name="upload" options={{ title: 'Upload', tabBarIcon: icon('upload-file') }} />
      <Tabs.Screen name="more" options={{ title: 'More', tabBarIcon: icon('more-horiz') }} />
    </Tabs>
  );
}
