// More: the server and app password (kept in secure storage), what the index holds, and links.
import Constants from 'expo-constants';
import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';

import { TopBar } from '@/components/TopBar';
import { Btn, Caps, ErrorText, Field, Header } from '@/components/ui';
import { api, fmt, saveSettings, settings } from '@/lib/api';
import { c, t } from '@/lib/theme';

type Info = { meta: Record<string, string | number>; vehicles: { vehicle_id: string; label: string; chunks_indexed: number }[] };

export default function More() {
  const s0 = settings();
  const [server, setServer] = useState(s0.base);
  const [pw, setPw] = useState(s0.password);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');
  const [info, setInfo] = useState<Info | null>(null);

  const refresh = () => api<Info>('/api/index').then((i) => { setInfo(i); setErr(''); }).catch((e) => setErr(e.message));
  useEffect(() => { refresh(); }, []);

  const save = async () => {
    await saveSettings(server, pw);
    setMsg('Saved.');
    refresh();
  };

  return (
    <View style={{ flex: 1, backgroundColor: c.canvas }}>
      <TopBar />
      <ScrollView contentContainerStyle={{ paddingBottom: 30 }} keyboardShouldPersistTaps="handled" keyboardDismissMode="interactive">
        <Header title="more" />
        <View style={st.box}>
          <Caps>Sign in</Caps>
          <Text style={[t.small, { marginVertical: 6 }]}>{"The same app password as the web app. Kept in this phone's secure storage."}</Text>
          <Field value={pw} onChangeText={setPw} placeholder="App password" secureTextEntry autoCapitalize="none" autoCorrect={false}
                 textContentType="password" autoComplete="password" />
          <Caps style={{ marginTop: 12 }}>Server</Caps>
          <Field style={{ marginTop: 6 }} value={server} onChangeText={setServer} autoCapitalize="none" autoCorrect={false} keyboardType="url" />
          <View style={{ flexDirection: 'row', gap: 8, marginTop: 10, alignItems: 'center' }}>
            <Btn title="Save" onPress={save} />
            {server !== s0.defaultUrl ? <Btn ghost title="Default server" onPress={() => setServer(s0.defaultUrl)} /> : null}
            <Text style={t.small}>{msg}</Text>
          </View>
          <ErrorText>{err}</ErrorText>
        </View>
        <View style={st.box}>
          <Caps>The index</Caps>
          {info ? (
            <>
              <Text style={[t.body, { marginTop: 6 }]}>{fmt(Number(info.meta.chunks))} passages · {fmt(info.vehicles.length)} vehicles</Text>
              <Text style={t.small}>Last updated {info.meta.built_at ? new Date(String(info.meta.built_at)).toLocaleString() : 'unknown'}</Text>
            </>
          ) : null}
          <View style={{ flexDirection: 'row', gap: 8, marginTop: 8 }}>
            <Btn ghost title="+ Add vehicles" onPress={() => router.push('/add')} />
          </View>
        </View>
        <View style={st.box}>
          <Caps>About</Caps>
          <Text style={[t.small, { marginTop: 6 }]}>
            {`Mechanic Assistant ${Constants.expoConfig?.version}. Answers come only from the manuals, with the pages they used. `}
            {"Voice input uses the phone's speech recognition."}
          </Text>
        </View>
      </ScrollView>
    </View>
  );
}

const st = StyleSheet.create({
  box: { marginHorizontal: 16, marginTop: 12, padding: 12, borderWidth: 1, borderColor: c.lineSoft, backgroundColor: c.paper },
});
