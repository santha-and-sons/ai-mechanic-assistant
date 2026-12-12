// Keeping screens up to date: load again when a screen comes back into view or the app comes back
// to the front, and swipe down to refresh. Screens still do their own first load and their own
// checking-back while something is being indexed or processed.
import { useFocusEffect } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { AppState, RefreshControl } from 'react-native';

import { c } from './theme';

export function useFresh(load: () => Promise<unknown> | void) {
  const fn = useRef(load);
  useEffect(() => { fn.current = load; });
  const focused = useRef(false);
  const seen = useRef(false);
  const [refreshing, setRefreshing] = useState(false);

  useFocusEffect(useCallback(() => {
    focused.current = true;
    if (seen.current) fn.current();  // the first time in, the screen's own load runs
    seen.current = true;
    return () => { focused.current = false; };
  }, []));

  useEffect(() => {
    const sub = AppState.addEventListener('change', (s) => { if (s === 'active' && focused.current) fn.current(); });
    return () => sub.remove();
  }, []);

  const onRefresh = useCallback(async () => {
    setRefreshing(true);
    try { await fn.current(); } catch { /* the screen shows its own error */ } finally { setRefreshing(false); }
  }, []);

  return { refreshing, onRefresh };
}

/** Swipe down to refresh: pass as a ScrollView or FlatList's refreshControl (a RefreshControl
 *  element itself, not a component wrapping one, which Android's ScrollView needs). */
export const pull = ({ refreshing, onRefresh }: { refreshing: boolean; onRefresh: () => void }) => (
  <RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={c.blue} colors={[c.blue]} />
);
