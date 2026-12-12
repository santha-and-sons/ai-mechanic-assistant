// More: who is signed in, what the index holds, and about.
import Constants from 'expo-constants';
import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';

import { TopBar } from '@/components/TopBar';
import { Btn, Caps, ErrorText, Header } from '@/components/ui';
import { api, fmt, settings, signOut } from '@/lib/api';
import { pull, useFresh } from '@/lib/fresh';
import { c, t } from '@/lib/theme';

type Info = { meta: Record<string, string | number>; vehicles: { vehicle_id: string; label: string; chunks_indexed: number }[] };

export default function More() {
  const [me, setMe] = useState<{ email: string; name: string } | null>(null);
  const [err, setErr] = useState('');
  const [info, setInfo] = useState<Info | null>(null);

  const refresh = () => {
    if (settings().session) api<{ email: string; name: string }>('/api/me').then(setMe).catch(() => {});
    return api<Info>('/api/index').then((i) => { setInfo(i); setErr(''); }).catch((e) => setErr(e.message));
  };
  useEffect(() => { refresh(); }, []);
  const fresh = useFresh(refresh);

  return (
    <View style={{ flex: 1, backgroundColor: c.canvas }}>
      <TopBar />
      <ScrollView contentContainerStyle={{ paddingBottom: 30 }} keyboardShouldPersistTaps="handled" keyboardDismissMode="interactive" refreshControl={pull(fresh)}>
        <Header title="more" />
        <View style={st.box}>
          <Caps>Signed in</Caps>
          <Text style={[t.body, { marginTop: 6 }]}>{settings().devPassword ? 'Developer mode' : me ? me.name || me.email : ' '}</Text>
          {me?.name ? <Text style={t.small}>{me.email}</Text> : null}
          <View style={{ flexDirection: 'row', marginTop: 10 }}>
            <Btn ghost title="Sign out" onPress={signOut} />
          </View>
          <ErrorText>{err}</ErrorText>
        </View>
        <View style={st.box}>
          <Caps>The index</Caps>
          {info ? (
            <>
              <Text style={[t.body, { marginTop: 6 }]}>{fmt(Number(info.meta.chunks))} passages · {fmt(info.vehicles.length)} vehicles</Text>
              <Text style={t.small}>Last updated {info.meta.built_at ? new Date(String(info.meta.built_at)).toLocaleString([], { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' }) : 'unknown'}</Text>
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
