// Settings: who is signed in, what the library holds, sign out, and the version.
import Constants from 'expo-constants';
import { useEffect, useState } from 'react';
import { Alert, ScrollView, Text, View } from 'react-native';

import { MenuButton } from '@/components/Menu';
import { TopBar } from '@/components/TopBar';
import { Cell, ErrorText, Group, Header } from '@/components/ui';
import { api, fmt, settings, signOut } from '@/lib/api';
import { pull, useFresh } from '@/lib/fresh';
import { c } from '@/lib/theme';

type Info = { meta: Record<string, string | number>; vehicles: { vehicle_id: string; label: string; chunks_indexed: number }[] };

const value = (text: string) => <Text style={{ fontSize: 17, color: c.muted }}>{text}</Text>;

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
  const built = info?.meta.built_at ? new Date(String(info.meta.built_at)).toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' }) : '';
  const askSignOut = () => Alert.alert('Sign out?', undefined, [
    { text: 'Cancel', style: 'cancel' }, { text: 'Sign out', style: 'destructive', onPress: signOut },
  ]);

  return (
    <View style={{ flex: 1, backgroundColor: c.group }}>
      <TopBar bg={c.group} left={<MenuButton />} />
      <ScrollView contentContainerStyle={{ paddingBottom: 40 }} refreshControl={pull(fresh)}>
        <Header title="Settings" />
        <Group title="Account">
          <Cell title={settings().devPassword ? 'Developer mode' : me ? me.name || me.email : ' '} sub={me?.name ? me.email : undefined} />
          <Cell title="Sign out" titleStyle={{ color: c.err }} onPress={askSignOut} />
        </Group>
        <Group title="Library" foot={built ? `Updated ${built}` : undefined}>
          <Cell title="Vehicles" right={value(info ? fmt(info.vehicles.length) : '–')} />
          <Cell title="Manual passages" right={value(info ? fmt(Number(info.meta.chunks)) : '–')} />
        </Group>
        {err ? <View style={{ marginHorizontal: 32 }}><ErrorText>{err}</ErrorText></View> : null}
        <Text style={{ fontSize: 13, color: c.muted, textAlign: 'center', marginTop: 28, marginHorizontal: 32, lineHeight: 18 }}>
          {`Mechanic Assistant ${Constants.expoConfig?.version}\nAnswers come only from the manuals.`}
        </Text>
      </ScrollView>
    </View>
  );
}
