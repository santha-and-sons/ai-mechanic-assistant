import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useEffect, useState } from 'react';
import { View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { Loading } from '@/components/ui';
import { loadSettings } from '@/lib/api';
import { AppState } from '@/lib/state';
import { c } from '@/lib/theme';

export default function RootLayout() {
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    loadSettings().finally(() => setLoaded(true));
  }, []);
  if (!loaded) {
    return <View style={{ flex: 1, backgroundColor: c.chrome, justifyContent: 'center' }}><Loading /></View>;
  }
  return (
    <SafeAreaProvider>
      <AppState>
        <StatusBar style="light" />
        <Stack screenOptions={{ headerStyle: { backgroundColor: c.chrome }, headerTintColor: '#fff', contentStyle: { backgroundColor: c.canvas } }}>
          <Stack.Screen name="(tabs)" options={{ headerShown: false }} />
          <Stack.Screen name="add" options={{ title: 'Add vehicles' }} />
          <Stack.Screen name="reader" options={{ presentation: 'modal', title: 'Manual' }} />
        </Stack>
      </AppState>
    </SafeAreaProvider>
  );
}
