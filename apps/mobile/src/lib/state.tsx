// App-wide state: the vehicle being worked on (chosen at the start of each chat), the chat open
// (lib/chats.ts keeps them), recent vehicles for one-tap picks, and the page the reader opens.
import * as SecureStore from 'expo-secure-store';
import { createContext, ReactNode, useCallback, useContext, useEffect, useState } from 'react';

import { newChatId } from './chats';

// note: shown at the top of the chat; registered: the car from its plate when the manual's engine may differ.
export type Chosen = { vehicle_id: string; label: string; note?: string; registered?: string };

type State = {
  vehicle: Chosen | null;
  ready: boolean; // a vehicle was chosen for the current chat
  chatId: string | null;
  recent: Chosen[];
  /** Start a chat about v, or reopen chat `id`. */
  choose: (v: Chosen, id?: string) => void;
  newChat: () => void;
};

const Ctx = createContext<State | null>(null);

export function AppState({ children }: { children: ReactNode }) {
  const [vehicle, setVehicle] = useState<Chosen | null>(null);
  const [ready, setReady] = useState(false);
  const [chatId, setChatId] = useState<string | null>(null);
  const [recent, setRecent] = useState<Chosen[]>([]);

  useEffect(() => {
    SecureStore.getItemAsync('recent').then((s) => s && setRecent(JSON.parse(s))).catch(() => {});
  }, []);

  const choose = useCallback((v: Chosen, id?: string) => {
    setVehicle(v);
    setChatId(id ?? newChatId());
    setReady(true);
    setRecent((r) => {
      const next = [{ vehicle_id: v.vehicle_id, label: v.label }, ...r.filter((x) => x.vehicle_id !== v.vehicle_id)].slice(0, 5);
      SecureStore.setItemAsync('recent', JSON.stringify(next)).catch(() => {});
      return next;
    });
  }, []);

  const newChat = useCallback(() => { setReady(false); setChatId(null); }, []);

  return <Ctx.Provider value={{ vehicle, ready, chatId, recent, choose, newChat }}>{children}</Ctx.Provider>;
}

export function useApp() {
  const s = useContext(Ctx);
  if (!s) throw new Error('useApp outside AppState');
  return s;
}

// What the reader screen opens (too big for route params): set it, then navigate to /reader.
export type ReaderRequest = {
  vehicle: { vehicle_id: string; label: string };
  ref: { key?: string; path?: string };
  passage?: string;
  label?: string;
  sources?: { n: number; key: string; text: string; title: string; name: string; cited: boolean }[];
};
let pending: ReaderRequest | null = null;
export const setReader = (r: ReaderRequest) => {
  pending = r;
};
export const takeReader = () => pending;
