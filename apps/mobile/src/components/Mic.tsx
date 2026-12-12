// Voice input: iOS/Android speech recognition (en-AU), with words shown as they are heard.
import { MaterialIcons } from '@expo/vector-icons';
import { ExpoSpeechRecognitionModule, useSpeechRecognitionEvent } from 'expo-speech-recognition';
import { Ref, useImperativeHandle, useRef, useState } from 'react';
import { Alert, Pressable, StyleSheet } from 'react-native';

import { useAirpods } from '@/lib/airpods';
import { c } from '@/lib/theme';

export type MicHandle = { cancel: () => void };

/** onText: what has been heard so far (replaces the text); onDone: they stopped talking.
 *  ref.cancel(): stop listening and drop anything still to come (the question was sent already). */
export function Mic({ onText, onDone, base = '', ref }:
  { onText: (t: string) => void; onDone?: (t: string) => void; base?: string; ref?: Ref<MicHandle> }) {
  const [on, setOn] = useState(false);
  const mine = useRef(false); // several Mic buttons share the one recogniser
  const heard = useRef('');
  const voice = useAirpods();

  useImperativeHandle(ref, () => ({
    cancel: () => {
      if (!mine.current) return;
      mine.current = false; // later 'result' / 'end' events are not ours any more: no refill, no second send
      heard.current = '';
      setOn(false);
      ExpoSpeechRecognitionModule.abort();
    },
  }), []);

  useSpeechRecognitionEvent('result', (e) => {
    if (!mine.current) return;
    heard.current = (base ? base.trim() + ' ' : '') + (e.results[0]?.transcript ?? '');
    onText(heard.current);
  });
  useSpeechRecognitionEvent('end', () => {
    if (!mine.current) return;
    mine.current = false;
    setOn(false);
    if (heard.current.trim() && onDone) onDone(heard.current);
  });
  useSpeechRecognitionEvent('error', (e) => {
    if (!mine.current) return;
    if (e.error === 'not-allowed') Alert.alert('Microphone', 'Allow the microphone and speech recognition in Settings to speak your question.');
  });

  const press = async () => {
    if (voice.phase !== 'off') {   // AirPods mode has the microphone
      Alert.alert('AirPods mode is on', 'Just say "mechanic" and your question, or stop AirPods mode first.');
      return;
    }
    if (on) {
      ExpoSpeechRecognitionModule.stop();
      return;
    }
    const p = await ExpoSpeechRecognitionModule.requestPermissionsAsync();
    if (!p.granted) {
      Alert.alert('Microphone', 'Allow the microphone and speech recognition in Settings to speak your question.');
      return;
    }
    heard.current = '';
    mine.current = true;
    setOn(true);
    ExpoSpeechRecognitionModule.start({ lang: 'en-AU', interimResults: true, continuous: false });
  };

  return (
    <Pressable accessibilityLabel={on ? 'Stop listening' : 'Speak'} onPress={press} style={[s.mic, on && s.on]}>
      <MaterialIcons name="mic" size={20} color={on ? '#fff' : c.muted} />
    </Pressable>
  );
}

const s = StyleSheet.create({
  mic: { width: 42, height: 42, borderWidth: 1, borderColor: c.line, backgroundColor: '#fff', alignItems: 'center', justifyContent: 'center' },
  on: { backgroundColor: c.err, borderColor: c.err },
});
