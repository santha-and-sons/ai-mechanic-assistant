// Development only: mechanic://airpods-say?text=... acts as if AirPods mode just heard `text`
// (to drive the conversation in the simulator, where nobody is talking into the microphone).
import { router, useLocalSearchParams } from 'expo-router';
import { useEffect } from 'react';

import { useAirpods } from '@/lib/airpods';

export default function AirpodsSay() {
  const { text } = useLocalSearchParams<{ text?: string }>();
  const voice = useAirpods();
  useEffect(() => {
    if (router.canGoBack()) router.back(); else router.replace('/');
    if (__DEV__ && text) setTimeout(() => voice.devHear(text), 300);
  }, [text]); // eslint-disable-line react-hooks/exhaustive-deps
  return null;
}
