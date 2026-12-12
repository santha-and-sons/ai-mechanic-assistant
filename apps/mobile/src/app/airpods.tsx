// mechanic://airpods: start AirPods mode from outside the app (a Shortcut on the Action button or
// Back Tap), then show the Ask screen.
import { router } from 'expo-router';
import { useEffect } from 'react';

import { useAirpods } from '@/lib/airpods';

export default function AirpodsLink() {
  const voice = useAirpods();
  useEffect(() => {
    router.replace('/');
    if (voice.available && voice.phase === 'off') voice.start();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return null;
}
