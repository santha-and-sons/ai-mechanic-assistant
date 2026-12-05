import { router, Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useCallback, useEffect, useState } from 'react';
import { Pressable, Text, View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { SignIn } from '@/components/SignIn';
import { Loading } from '@/components/ui';
import { api, AuthError, loadSettings } from '@/lib/api';
import { AppState } from '@/lib/state';
import { c } from '@/lib/theme';

export default function RootLayout() {
  // 'checking' until we know whether the server takes our password; 'signin' asks for it.
  const [stage, setStage] = useState<'checking' | 'signin' | 'ready'>('checking');

  const check = useCallback(async () => {
    try {
      await api('/api/config');
      setStage('ready');
    } catch (e) {
      // Wrong or missing password: ask for it. Anything else (offline...) shows up on the screens.
      setStage(e instanceof AuthError ? 'signin' : 'ready');
    }
  }, []);

  useEffect(() => {
    loadSettings().finally(check);
  }, [check]);

  if (stage === 'checking') {
    return <View style={{ flex: 1, backgroundColor: c.chrome, justifyContent: 'center' }}><Loading /></View>;
  }
  if (stage === 'signin') {
    return (
      <SafeAreaProvider>
        <StatusBar style="light" />
        <SignIn onDone={check} />
      </SafeAreaProvider>
    );
  }
  return (
    <SafeAreaProvider>
      <AppState>
        <StatusBar style="light" />
        <Stack screenOptions={{ headerStyle: { backgroundColor: c.chrome }, headerTintColor: '#fff', contentStyle: { backgroundColor: c.canvas },
                                headerBackButtonDisplayMode: 'minimal' }}>
          <Stack.Screen name="(tabs)" options={{ headerShown: false }} />
          <Stack.Screen name="add" options={{ title: 'Add vehicles' }} />
          <Stack.Screen name="history" options={{
            presentation: 'modal', title: 'Chats',
            headerRight: () => (
              <Pressable accessibilityRole="button" onPress={() => router.back()} hitSlop={10}>
                <Text style={{ color: '#fff', fontSize: 16, fontWeight: '600' }}>Done</Text>
              </Pressable>
            ),
          }} />
          <Stack.Screen name="reader" options={{
            presentation: 'modal', title: 'Manual',
            headerRight: () => (
              <Pressable accessibilityRole="button" onPress={() => router.back()} hitSlop={10}>
                <Text style={{ color: '#fff', fontSize: 16, fontWeight: '600' }}>Done</Text>
              </Pressable>
            ),
          }} />
        </Stack>
      </AppState>
    </SafeAreaProvider>
  );
}
