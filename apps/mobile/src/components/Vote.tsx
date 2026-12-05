// Thumbs up / down at the right-hand edge under an answer, with an optional note after a thumbs down.
// The votes are kept on the server (rag/src/mechanic_rag/feedback.py) for reviewing what testers found wrong.
import { MaterialIcons } from '@expo/vector-icons';
import { useRef } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { Btn, Field } from '@/components/ui';
import { c, t } from '@/lib/theme';

export type VoteState = { vote?: 'up' | 'down'; comment?: string; why?: boolean; voteErr?: string };

export function Vote({ m, onVote }: { m: VoteState; onVote: (vote: 'up' | 'down', comment?: string) => void }) {
  // The note box keeps its own text (read on Send), so fast typing is never cut short by re-renders.
  const note = useRef('');
  const thumb = (v: 'up' | 'down', label: string) => {
    const on = m.vote === v;
    return (
      <Pressable accessibilityRole="button" accessibilityLabel={label} accessibilityState={{ selected: on }} hitSlop={6}
        onPress={() => { if (!on) onVote(v); }}
        style={[s.thumb, on && { backgroundColor: v === 'up' ? c.ok : c.err, borderColor: v === 'up' ? c.ok : c.err }]}>
        <MaterialIcons name={v === 'up' ? 'thumb-up' : 'thumb-down'} size={16} color={on ? '#fff' : c.muted} />
      </Pressable>
    );
  };
  const sendNote = () => onVote('down', note.current.trim());
  return (
    <View style={s.row}>
      <View style={s.line}>
        <View style={{ flex: 1 }}>
          {m.voteErr ? <Text style={[t.small, { color: c.err }]}>{m.voteErr}</Text>
            : m.vote && !(m.vote === 'down' && m.why)
              ? <Text style={t.small}>Thanks{m.vote === 'down' ? (m.comment ? ', sent.' : ', noted.') : '.'}</Text> : null}
        </View>
        {thumb('up', 'Answer was right')}
        {thumb('down', 'Answer was wrong')}
      </View>
      {m.vote === 'down' && m.why ? (
        <View style={s.line}>
          <Field style={{ flex: 1 }} onChangeText={(v) => { note.current = v; }} placeholder="What was wrong? (optional)"
                 maxLength={1000} returnKeyType="send" onSubmitEditing={sendNote} autoFocus />
          <Btn small title="Send" onPress={sendNote} />
        </View>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  row: { marginTop: 10, gap: 6 },
  line: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  thumb: { borderWidth: 1, borderColor: c.line, backgroundColor: '#fff', width: 38, height: 32, alignItems: 'center', justifyContent: 'center' },
});
