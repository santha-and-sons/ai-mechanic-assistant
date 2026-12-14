import { router, Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useCallback, useEffect, useState } from 'react';
import { Pressable, Text, View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { SignIn } from '@/components/SignIn';
import { Loading } from '@/components/ui';
import { AirpodsProvider } from '@/lib/airpods';
import { api, loadSettings, NotInvited, onSignedOut, settings, signedIn } from '@/lib/api';
import { AppState } from '@/lib/state';
import { c } from '@/lib/theme';

export default function RootLayout() {
  // 'checking' until we know whether the server takes this phone's sign-in; 'signin' asks for one.
  const [stage, setStage] = useState<'checking' | 'signin' | 'ready'>('checking');
  const [waiting, setWaiting] = useState(''); // signed in with Apple but not approved yet: their email

  const check = useCallback(async () => {
    if (!signedIn()) { setStage('signin'); return; }
    try {
      await api(settings().session ? '/api/me' : '/api/config');
      setWaiting('');
      setStage('ready');
    } catch (e) {
      // Not signed in (api.ts has cleared the session): ask again. Offline etc. shows on the screens.
      if (e instanceof NotInvited) setWaiting(e.email);
      setStage(signedIn() ? 'ready' : 'signin');
    }
  }, []);

  useEffect(() => {
    onSignedOut(() => setStage('signin'));
    loadSettings().finally(check);
  }, [check]);

  if (stage === 'checking') {
    return <View style={{ flex: 1, backgroundColor: c.chrome, justifyContent: 'center' }}><Loading /></View>;
  }
  if (stage === 'signin') {
    return (
      <SafeAreaProvider>
        <StatusBar style="light" />
        <SignIn onDone={check} waiting={waiting} />
      </SafeAreaProvider>
    );
  }
  return (
    <SafeAreaProvider>
      <AppState>
      <AirpodsProvider>
        <StatusBar style="light" />
        <Stack screenOptions={{ headerStyle: { backgroundColor: c.chrome }, headerTintColor: '#fff', contentStyle: { backgroundColor: c.canvas },
                                headerBackButtonDisplayMode: 'minimal' }}>
          <Stack.Screen name="(tabs)" options={{ headerShown: false }} />
          <Stack.Screen name="add" options={{ title: 'Add vehicles' }} />
          <Stack.Screen name="history" options={{
            presentation: 'modal', title: 'Chats',
            headerRight: () => (
              <Pressable accessibilityRole="button" onPress={() => router.back()} hitSlop={10}>
                <Text style={{ color: '#fff', fontSize: 16, fontWeight: '600' }} maxFontSizeMultiplier={1.3}>Done</Text>
              </Pressable>
            ),
          }} />
          <Stack.Screen name="reader" options={{
            presentation: 'modal', title: 'Manual',
            headerRight: () => (
              <Pressable accessibilityRole="button" onPress={() => router.back()} hitSlop={10}>
                <Text style={{ color: '#fff', fontSize: 16, fontWeight: '600' }} maxFontSizeMultiplier={1.3}>Done</Text>
              </Pressable>
            ),
          }} />
          <Stack.Screen name="airpods" options={{ headerShown: false, animation: 'none' }} />
          <Stack.Screen name="voice-check" options={{ title: 'Voice check' }} />
          <Stack.Screen name="airpods-say" options={{ headerShown: false, animation: 'none', presentation: 'transparentModal' }} />
        </Stack>
      </AirpodsProvider>
      </AppState>
    </SafeAreaProvider>
  );
}
