// Voice input: iOS/Android speech recognition (en-AU), with words shown as they are heard.
import { MaterialIcons } from '@expo/vector-icons';
import { ExpoSpeechRecognitionModule, useSpeechRecognitionEvent } from 'expo-speech-recognition';
import { Ref, useImperativeHandle, useRef, useState } from 'react';
import { Alert, Pressable, StyleSheet, Text } from 'react-native';

import { c } from '@/lib/theme';

export type MicHandle = { cancel: () => void };

/** small: inside a field; big: the landing page's glove-sized button, with words under it. */
type Size = 'small' | 'big';

/** onText: what has been heard so far (replaces the text); onDone: they stopped talking.
 *  ref.cancel(): stop listening and drop anything still to come (the question was sent already). */
export function Mic({ onText, onDone, base = '', ref, size = 'small', hint }:
  { onText: (t: string) => void; onDone?: (t: string) => void; base?: string; ref?: Ref<MicHandle>; size?: Size; hint?: string }) {
  const [on, setOn] = useState(false);
  const mine = useRef(false); // several Mic buttons share the one recogniser
  const heard = useRef('');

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

  if (size === 'big') return (
    <>
      <Pressable accessibilityRole="button" accessibilityLabel={on ? 'Stop listening' : 'Speak'} onPress={press}
        style={({ pressed }) => [s.big, on && s.on, pressed && { transform: [{ scale: 0.96 }] }]}>
        <MaterialIcons name={on ? 'stop' : 'mic'} size={56} color="#fff" />
        <Text style={s.bigLabel} maxFontSizeMultiplier={1.3}>{on ? 'Stop' : 'Speak'}</Text>
      </Pressable>
      {hint ? <Text style={s.hint} maxFontSizeMultiplier={1.4}>{on ? 'Listening… tap to stop' : hint}</Text> : null}
    </>
  );
  return (
    <Pressable accessibilityRole="button" accessibilityLabel={on ? 'Stop listening' : 'Speak'} onPress={press} hitSlop={4} style={[s.mic, on && s.on]}>
      <MaterialIcons name="mic" size={22} color={on ? '#fff' : c.muted} />
    </Pressable>
  );
}

const s = StyleSheet.create({
  mic: { width: 36, height: 36, borderRadius: 18, alignItems: 'center', justifyContent: 'center' },
  on: { backgroundColor: c.err },
  big: { alignSelf: 'stretch', height: 113, borderRadius: 12, backgroundColor: c.blue, flexDirection: 'row', alignItems: 'center',
         justifyContent: 'center', gap: 14,
         shadowColor: c.blue, shadowOpacity: 0.35, shadowRadius: 18, shadowOffset: { width: 0, height: 8 } },
  bigLabel: { fontSize: 28, fontWeight: '600', color: '#fff' },
  hint: { fontSize: 17, color: c.text2, textAlign: 'center', marginTop: 18, marginHorizontal: 32, lineHeight: 23 },
});
