// Voice input: iOS/Android speech recognition (en-AU), with words shown as they are heard.
import { MaterialIcons } from '@expo/vector-icons';
import { ExpoSpeechRecognitionModule, useSpeechRecognitionEvent } from 'expo-speech-recognition';
import { useRef, useState } from 'react';
import { Alert, Pressable, StyleSheet } from 'react-native';

import { c } from '@/lib/theme';

/** onText: what has been heard so far (replaces the text); onDone: they stopped talking. */
export function Mic({ onText, onDone, base = '' }: { onText: (t: string) => void; onDone?: (t: string) => void; base?: string }) {
  const [on, setOn] = useState(false);
  const mine = useRef(false); // several Mic buttons share the one recogniser
  const heard = useRef('');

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
