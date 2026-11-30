// First launch (or a changed password): the app password, before anything else.
import { useState } from 'react';
import { KeyboardAvoidingView, Platform, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { Btn, ErrorText, Field } from '@/components/ui';
import { api, saveSettings, settings } from '@/lib/api';
import { c, t } from '@/lib/theme';

export function SignIn({ onDone }: { onDone: () => void }) {
  const insets = useSafeAreaInsets();
  const [pw, setPw] = useState('');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);

  const go = async () => {
    setBusy(true); setErr('');
    await saveSettings(settings().base, pw.trim());
    try {
      await api('/api/config');
      onDone();
    } catch (e) {
      setErr((e as Error).message.includes('password') ? 'That password is not right. Check it and try again.' : (e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <View style={{ flex: 1, backgroundColor: c.chrome }}>
      <View style={[s.bar, { paddingTop: insets.top + 6 }]}><Text style={s.brand}>Mechanic Assistant</Text></View>
      <KeyboardAvoidingView style={s.body} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        <Text style={t.h1}>sign in</Text>
        <Text style={[t.small, { marginVertical: 8 }]}>Enter the app password you were given. It is kept in this phone&apos;s secure storage.</Text>
        <Field value={pw} onChangeText={setPw} placeholder="App password" secureTextEntry autoCapitalize="none" autoCorrect={false}
               textContentType="password" autoComplete="password" returnKeyType="go" onSubmitEditing={go} autoFocus />
        <ErrorText>{err}</ErrorText>
        <View style={{ marginTop: 8 }}><Btn title={busy ? 'Checking…' : 'Sign in'} onPress={go} disabled={busy || !pw.trim()} /></View>
      </KeyboardAvoidingView>
    </View>
  );
}

const s = StyleSheet.create({
  bar: { backgroundColor: c.chrome, paddingHorizontal: 16, paddingBottom: 10 },
  brand: { color: '#fff', fontSize: 12, letterSpacing: 1, textTransform: 'uppercase' },
  body: { flex: 1, backgroundColor: c.canvas, padding: 16, justifyContent: 'flex-start' },
});
