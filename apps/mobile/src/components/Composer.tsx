// The bar at the bottom of a chat, ChatGPT style: + (add a photo from the camera), the message
// box with its mic, and Send, which turns into Stop while an answer is being written.
import { MaterialIcons } from '@expo/vector-icons';
import { Ref, useImperativeHandle, useRef, useState } from 'react';
import { ActionSheetIOS, Alert, Image, Platform, Pressable, StyleSheet, TextInput, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { Mic, MicHandle } from '@/components/Mic';
import { Field } from '@/components/ui';
import { type Photo, takePhoto } from '@/lib/photo';
import { c } from '@/lib/theme';

export type ComposerHandle = { clear: () => void };

export function Composer({ onSend, onStop, busy, placeholder, ref }: {
  onSend: (text: string, photo: Photo | null) => void;
  onStop: () => void;
  busy: boolean;
  placeholder: string;
  ref?: Ref<ComposerHandle>;
}) {
  const insets = useSafeAreaInsets();
  const [text, setText] = useState('');
  const [photo, setPhoto] = useState<Photo | null>(null);
  const input = useRef<TextInput>(null);
  const mic = useRef<MicHandle>(null);

  // Clear the box for good: stop the microphone first (its last words would fill it again), and
  // clear the native field too (an iOS multiline field can keep or restore text, e.g. dictation).
  const clear = () => { mic.current?.cancel(); setText(''); setPhoto(null); input.current?.clear(); };
  useImperativeHandle(ref, () => ({ clear }), []);

  const send = (said: string) => {
    if (busy || (!said.trim() && !photo)) return;
    const p = photo;
    clear();
    onSend(said, p);
  };

  const add = () => {
    const camera = () => takePhoto().then((p) => p && setPhoto(p)).catch((e: Error) => Alert.alert('Camera', e.message));
    if (Platform.OS !== 'ios') { camera(); return; }
    ActionSheetIOS.showActionSheetWithOptions({ options: ['Take photo', 'Cancel'], cancelButtonIndex: 1 },
      (i) => { if (i === 0) camera(); });
  };

  const canSend = !!text.trim() || !!photo;
  return (
    <View style={[s.bar, { paddingBottom: Math.max(8, insets.bottom) }]}>
      {photo ? (
        <View style={s.attached}>
          <Image source={{ uri: photo.uri }} style={s.thumb} accessibilityLabel="Photo to send" />
          <Pressable accessibilityRole="button" accessibilityLabel="Remove photo" onPress={() => setPhoto(null)} hitSlop={8} style={s.unattach}>
            <MaterialIcons name="close" size={14} color="#fff" />
          </Pressable>
        </View>
      ) : null}
      <View style={s.row}>
        <Pressable accessibilityRole="button" accessibilityLabel="Add a photo" onPress={add} disabled={busy}
          style={({ pressed }) => [s.round, s.plus, busy && { opacity: 0.4 }, pressed && { backgroundColor: c.rowHover }]}>
          <MaterialIcons name="add" size={26} color={c.text} />
        </Pressable>
        <View style={s.pill}>
          <Field ref={input} style={s.input} value={text} onChangeText={setText} multiline placeholder={placeholder} />
          <Mic ref={mic} base="" onText={setText} onDone={send} />
        </View>
        {busy ? (
          <Pressable accessibilityRole="button" accessibilityLabel="Stop" onPress={onStop}
            style={({ pressed }) => [s.round, s.stop, pressed && { opacity: 0.7 }]}>
            <MaterialIcons name="stop" size={22} color="#fff" />
          </Pressable>
        ) : (
          <Pressable accessibilityRole="button" accessibilityLabel="Send" onPress={() => send(text)} disabled={!canSend}
            style={({ pressed }) => [s.round, s.send, !canSend && { backgroundColor: '#c7c7cc' }, pressed && { backgroundColor: c.blueHover }]}>
            <MaterialIcons name="arrow-upward" size={24} color="#fff" />
          </Pressable>
        )}
      </View>
    </View>
  );
}

const s = StyleSheet.create({
  bar: { paddingHorizontal: 10, paddingTop: 8, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: c.line, backgroundColor: '#fff' },
  row: { flexDirection: 'row', gap: 8, alignItems: 'flex-end' },
  round: { width: 44, height: 44, borderRadius: 22, alignItems: 'center', justifyContent: 'center' },
  plus: { backgroundColor: c.fill },
  send: { backgroundColor: c.blue },
  stop: { backgroundColor: c.text },
  pill: { flex: 1, flexDirection: 'row', alignItems: 'flex-end', backgroundColor: c.fill, borderRadius: 22, paddingRight: 4, paddingBottom: 4, minHeight: 44 },
  input: { flex: 1, maxHeight: 120, minHeight: 44, paddingTop: 11, paddingBottom: 11, paddingHorizontal: 16, backgroundColor: 'transparent', fontSize: 17 },
  attached: { alignSelf: 'flex-start', marginLeft: 52, marginBottom: 8 },
  thumb: { width: 72, height: 72, borderRadius: 12, backgroundColor: c.fill },
  unattach: { position: 'absolute', top: -6, right: -6, width: 22, height: 22, borderRadius: 11, backgroundColor: c.text,
              alignItems: 'center', justifyContent: 'center' },
});
