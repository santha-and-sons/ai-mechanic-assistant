// Chats kept on the phone (newest first), so earlier ones can be reopened from Chats.
import AsyncStorage from '@react-native-async-storage/async-storage';
import * as SecureStore from 'expo-secure-store';

import type { Message } from './types';

export type SavedChat = { id: string; vehicle_id: string; label: string; title: string; at: number; msgs: Message[] };

const KEY = 'chats';
const OLD_KEY = 'chat'; // the single chat kept before there was a list
const MAX = 50;

export const newChatId = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 8);

export async function listChats(): Promise<SavedChat[]> {
  try {
    const raw = await AsyncStorage.getItem(KEY);
    let chats: SavedChat[] = raw ? JSON.parse(raw) : [];
    const old = await AsyncStorage.getItem(OLD_KEY);
    if (old || chats.some((c) => !c.label)) {  // move the old single chat into the list, once
      // the old chat kept no vehicle name: take it from the recent vehicles
      const recent: { vehicle_id: string; label: string }[] = JSON.parse((await SecureStore.getItemAsync('recent').catch(() => null)) || '[]');
      const name = (id: string) => recent.find((r) => r.vehicle_id === id)?.label ?? 'Vehicle';
      if (old) {
        const o = JSON.parse(old);
        const first = (o.msgs as Message[]).find((m) => m.role === 'user');
        if (first) chats = [{ id: newChatId(), vehicle_id: o.vehicle_id, label: '', title: first.text, at: o.at, msgs: o.msgs }, ...chats];
        await AsyncStorage.removeItem(OLD_KEY);
      }
      chats = chats.map((c) => (c.label ? c : { ...c, label: name(c.vehicle_id) }));
      await AsyncStorage.setItem(KEY, JSON.stringify(chats));
    }
    return chats;
  } catch {
    return [];
  }
}

export async function getChat(id: string): Promise<SavedChat | undefined> {
  return (await listChats()).find((c) => c.id === id);
}

export async function saveChat(chat: SavedChat) {
  const rest = (await listChats()).filter((c) => c.id !== chat.id);
  await AsyncStorage.setItem(KEY, JSON.stringify([chat, ...rest].slice(0, MAX))).catch(() => {});
}

export async function deleteChat(id: string) {
  const rest = (await listChats()).filter((c) => c.id !== id);
  await AsyncStorage.setItem(KEY, JSON.stringify(rest)).catch(() => {});
}

/** "2:14 pm" today, "Yesterday", else "12 Dec". */
export function when(at: number) {
  const d = new Date(at);
  const today = new Date();
  const days = Math.round((new Date(today.toDateString()).getTime() - new Date(d.toDateString()).getTime()) / 864e5);
  if (days === 0) return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (days === 1) return 'Yesterday';
  return d.toLocaleDateString([], { day: 'numeric', month: 'short' });
}
