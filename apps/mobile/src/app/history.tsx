// Chats: earlier chats kept on this phone, newest first. Tap one to carry on with it.
import { MaterialIcons } from '@expo/vector-icons';
import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { FlatList, Pressable, StyleSheet, Text, View } from 'react-native';

import { Empty, Loading } from '@/components/ui';
import { deleteChat, listChats, SavedChat, when } from '@/lib/chats';
import { useApp } from '@/lib/state';
import { c, t } from '@/lib/theme';

export default function History() {
  const { choose, chatId } = useApp();
  const [chats, setChats] = useState<SavedChat[] | null>(null);

  useEffect(() => { listChats().then(setChats); }, []);

  const open = (ch: SavedChat) => {
    choose({ vehicle_id: ch.vehicle_id, label: ch.label }, ch.id);
    router.back();
    router.navigate('/');
  };
  const remove = async (id: string) => {
    await deleteChat(id);
    setChats((all) => (all ?? []).filter((x) => x.id !== id));
  };

  if (!chats) return <Loading />;
  return (
    <FlatList
      style={{ backgroundColor: c.canvas }}
      data={chats}
      keyExtractor={(ch) => ch.id}
      renderItem={({ item: ch }) => (
        <Pressable onPress={() => open(ch)} style={({ pressed }) => [s.row, pressed && { backgroundColor: c.rowHover }, ch.id === chatId && { backgroundColor: c.rowOn }]}>
          <View style={{ flex: 1 }}>
            <Text style={t.body} numberOfLines={2}>{ch.title}</Text>
            <Text style={t.small} numberOfLines={2}>{ch.label} · {when(ch.at)}</Text>
          </View>
          <Pressable accessibilityRole="button" accessibilityLabel="Delete chat" hitSlop={8} onPress={() => remove(ch.id)} style={s.del}>
            <MaterialIcons name="delete-outline" size={20} color={c.muted} />
          </Pressable>
        </Pressable>
      )}
      ListEmptyComponent={<Empty>No chats yet. They are kept here after your first question.</Empty>}
    />
  );
}

const s = StyleSheet.create({
  row: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingVertical: 12, paddingLeft: 16, paddingRight: 8,
         borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: c.lineSoft, backgroundColor: '#fff' },
  del: { width: 36, height: 36, alignItems: 'center', justifyContent: 'center' },
});
