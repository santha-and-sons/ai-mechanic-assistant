// App-wide state: the vehicle being worked on (chosen at the start of each chat), recent
// vehicles for one-tap picks, and the page the reader screen should open.
import * as SecureStore from 'expo-secure-store';
import { createContext, ReactNode, useCallback, useContext, useEffect, useState } from 'react';

export type Chosen = { vehicle_id: string; label: string; note?: string };

type State = {
  vehicle: Chosen | null;
  ready: boolean; // a vehicle was chosen for the current chat
  recent: Chosen[];
  choose: (v: Chosen) => void;
  newChat: () => void;
};

const Ctx = createContext<State | null>(null);

export function AppState({ children }: { children: ReactNode }) {
  const [vehicle, setVehicle] = useState<Chosen | null>(null);
  const [ready, setReady] = useState(false);
  const [recent, setRecent] = useState<Chosen[]>([]);

  useEffect(() => {
    SecureStore.getItemAsync('recent').then((s) => s && setRecent(JSON.parse(s))).catch(() => {});
  }, []);

  const choose = useCallback((v: Chosen) => {
    setVehicle(v);
    setReady(true);
    setRecent((r) => {
      const next = [{ vehicle_id: v.vehicle_id, label: v.label }, ...r.filter((x) => x.vehicle_id !== v.vehicle_id)].slice(0, 5);
      SecureStore.setItemAsync('recent', JSON.stringify(next)).catch(() => {});
      return next;
    });
  }, []);

  const newChat = useCallback(() => setReady(false), []);

  return <Ctx.Provider value={{ vehicle, ready, recent, choose, newChat }}>{children}</Ctx.Provider>;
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
