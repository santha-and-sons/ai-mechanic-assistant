// One-time hints: shown until the person has done the thing once (e.g. opened a manual page from a
// source), then never again on this phone.
import * as SecureStore from 'expo-secure-store';
import { useEffect, useState } from 'react';

const done: Record<string, boolean | undefined> = {};
const subs = new Set<() => void>();

/** [whether to show the hint, call when it's been done]. Not shown until the phone has said it's new. */
export function useHint(name: string): [boolean, () => void] {
  const [, render] = useState(0);
  useEffect(() => {
    const on = () => render((n) => n + 1);
    subs.add(on);
    if (done[name] === undefined) {
      SecureStore.getItemAsync(`hint:${name}`)
        .then((v) => { done[name] = v === '1'; subs.forEach((f) => f()); })
        .catch(() => { done[name] = false; on(); });
    }
    return () => { subs.delete(on); };
  }, [name]);
  const seen = () => {
    if (done[name]) return;
    done[name] = true;
    SecureStore.setItemAsync(`hint:${name}`, '1').catch(() => {});
    subs.forEach((f) => f());
  };
  return [done[name] === false, seen];
}
