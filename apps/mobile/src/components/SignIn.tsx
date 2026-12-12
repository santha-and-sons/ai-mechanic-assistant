// Before anything else: Sign in with Apple. Only people on the approved list get past it.
// "Developer" underneath takes the web app's password instead (simulator, or a phone without Apple sign-in set up).
import * as AppleAuthentication from 'expo-apple-authentication';
import { useEffect, useState } from 'react';
import { ActivityIndicator, KeyboardAvoidingView, Platform, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { api, NotInvited, setDevPassword, setSession } from '@/lib/api';
import { c } from '@/lib/theme';

export function SignIn({ onDone, waiting: waiting0 = '' }: { onDone: () => void; waiting?: string }) {
  const insets = useSafeAreaInsets();
  const [available, setAvailable] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [waiting, setWaiting] = useState(waiting0); // signed in, not approved yet: their email
  const [dev, setDev] = useState(false); // developer mode: the password box
  const [pw, setPw] = useState('');

  const devGo = async () => {
    if (!pw.trim()) return;
    setBusy(true); setErr('');
    await setDevPassword(pw.trim());
    try {
      await api('/api/config');
      onDone();
    } catch (e) {
      await setDevPassword('');
      setErr((e as Error).message.toLowerCase().includes('password') || (e as Error).message.includes('sign in') ? 'Wrong password.' : (e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    AppleAuthentication.isAvailableAsync().then(setAvailable).catch(() => setAvailable(false));
  }, []);

  const go = async () => {
    setErr('');
    try {
      const cred = await AppleAuthentication.signInAsync({
        requestedScopes: [AppleAuthentication.AppleAuthenticationScope.FULL_NAME, AppleAuthentication.AppleAuthenticationScope.EMAIL],
      });
      setBusy(true);
      // Apple gives the name only the first time; the server keeps it with the session.
      const name = [cred.fullName?.givenName, cred.fullName?.familyName].filter(Boolean).join(' ');
      const out = await api<{ token: string }>('/api/auth/apple', { method: 'POST', body: { identity_token: cred.identityToken, name } });
      await setSession(out.token);
      onDone();
    } catch (e) {
      const code = (e as { code?: string }).code || '';
      if (code === 'ERR_REQUEST_CANCELED') return; // closed the sheet
      if (e instanceof NotInvited) setWaiting(e.email || 'your Apple ID');
      // Apple's own errors read like "The authorization attempt failed for an unknown reason".
      else if (code.startsWith('ERR_REQUEST')) setErr("Couldn't sign in with Apple. Try again.");
      else setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
    <View style={[s.screen, { paddingTop: insets.top, paddingBottom: insets.bottom + 12 }]}>
      <View style={s.middle}>
        <Text style={s.brand}>Mechanic Assistant</Text>
        {waiting && !dev ? (
          <View style={s.note}>
            <Text style={s.noteHead}>Not approved yet</Text>
            <Text style={s.noteText}>{waiting}</Text>
          </View>
        ) : null}
        {err ? <Text style={s.err}>{err}</Text> : null}
      </View>
      {busy ? <ActivityIndicator color="#fff" style={{ height: 50 }} /> : dev ? (
        <View style={s.devRow}>
          <TextInput style={s.pw} value={pw} onChangeText={setPw} placeholder="Password" placeholderTextColor="rgba(255,255,255,0.45)"
                     secureTextEntry autoCapitalize="none" autoCorrect={false} autoFocus returnKeyType="go" onSubmitEditing={devGo}
                     accessibilityLabel="Developer password" />
          <Pressable accessibilityRole="button" accessibilityLabel="Sign in with password" onPress={devGo} disabled={!pw.trim()}
                     style={[s.go, !pw.trim() && { opacity: 0.4 }]}>
            <Text style={s.goText}>→</Text>
          </Pressable>
        </View>
      ) : available ? (
        <AppleAuthentication.AppleAuthenticationButton
          buttonType={waiting ? AppleAuthentication.AppleAuthenticationButtonType.CONTINUE : AppleAuthentication.AppleAuthenticationButtonType.SIGN_IN}
          buttonStyle={AppleAuthentication.AppleAuthenticationButtonStyle.WHITE}
          cornerRadius={8}
          style={s.apple}
          onPress={go}
        />
      ) : available === false ? (
        <Text style={[s.noteText, { height: 50 }]}>{Platform.OS === 'ios' ? 'Sign in with Apple is not available on this device.' : 'Sign in with Apple is iPhone only.'}</Text>
      ) : null}
      <Pressable accessibilityRole="button" onPress={() => { setDev((d) => !d); setErr(''); setPw(''); }} hitSlop={10} style={s.devLink}>
        <Text style={s.devText}>{dev ? 'Sign in with Apple' : 'Developer'}</Text>
      </Pressable>
    </View>
    </KeyboardAvoidingView>
  );
}

const s = StyleSheet.create({
  screen: { flex: 1, backgroundColor: c.chrome, paddingHorizontal: 24 },
  middle: { flex: 1, justifyContent: 'center', alignItems: 'center', gap: 20 },
  brand: { color: '#fff', fontSize: 15, letterSpacing: 3, textTransform: 'uppercase' },
  note: { alignItems: 'center', gap: 4 },
  noteHead: { color: '#fff', fontSize: 17, fontWeight: '600' },
  noteText: { color: 'rgba(255,255,255,0.7)', fontSize: 14, textAlign: 'center' },
  err: { color: '#ff9b9b', fontSize: 14, textAlign: 'center' },
  apple: { width: '100%', height: 50 },
  devRow: { flexDirection: 'row', gap: 8, height: 50 },
  pw: { flex: 1, borderWidth: 1, borderColor: 'rgba(255,255,255,0.3)', borderRadius: 8, color: '#fff', fontSize: 17, paddingHorizontal: 14 },
  go: { width: 50, borderRadius: 8, backgroundColor: '#fff', alignItems: 'center', justifyContent: 'center' },
  goText: { fontSize: 22, color: '#000' },
  devLink: { alignSelf: 'center', marginTop: 16, padding: 4 },
  devText: { color: 'rgba(255,255,255,0.45)', fontSize: 13 },
});
