// The answer: light Markdown (headings, lists, bold) with [n] citations as tappable chips that open
// the manual page (the same numbers as the source cards under the answer).
import { Fragment } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { c, t } from '@/lib/theme';

/** The answer streams with a <followups> block at the end: never show it, or the start of it. */
export function visible(text: string): string {
  let out = text.replace(/\s*<followups>[\s\S]*$/, '');
  const i = out.lastIndexOf('<');
  if (i >= 0 && '<followups>'.startsWith(out.slice(i))) out = out.slice(0, i);
  return out;
}

function Inline({ text, onCite }: { text: string; onCite: (n: number) => void }) {
  const parts = text.split(/(\*\*.+?\*\*|\[\d+\])/g).filter(Boolean);
  return (
    <>
      {parts.map((p, i) => {
        const cite = p.match(/^\[(\d+)\]$/);
        if (cite) {
          // No break inside or between chips ([1][2] wrap as one): iOS paints the rest of a
          // line in the colour of a chip that ends it, so a line may only end in plain text.
          const gap = /^\[\d+\]$/.test(parts[i + 1] ?? '') ? ' ' : '';
          return (
            <Fragment key={i}>
              <Text style={s.cite} onPress={() => onCite(Number(cite[1]))}>{` ${cite[1]} `}</Text>{gap}
            </Fragment>
          );
        }
        if (p.startsWith('**') && p.endsWith('**')) return <Text key={i} style={{ fontWeight: '700' }}>{p.slice(2, -2)}</Text>;
        return <Fragment key={i}>{p}</Fragment>;
      })}
    </>
  );
}

/** "No limit" as a number: iOS reuses text boxes, and one that had a line limit (a one-line title,
 *  say) keeps it when the new text asks for none (0 is the default, so it isn't sent), cutting the
 *  answer off mid-word. A limit no answer reaches is always sent. */
export const ALL = 100000;

export function AnswerText({ text, onCite, caret }: { text: string; onCite: (n: number) => void; caret?: boolean }) {
  const blocks: { kind: 'h' | 'p' | 'li' | 'ol'; text: string; n?: number }[] = [];
  for (const line of text.split('\n')) {
    const l = line.trim();
    let m: RegExpMatchArray | null;
    if (!l) continue;
    if ((m = l.match(/^#{1,6}\s+(.*)$/))) blocks.push({ kind: 'h', text: m[1] });
    else if ((m = l.match(/^[-*•]\s+(.*)$/))) blocks.push({ kind: 'li', text: m[1] });
    else if ((m = l.match(/^(\d+)[.)]\s+(.*)$/))) blocks.push({ kind: 'ol', text: m[2], n: Number(m[1]) });
    else blocks.push({ kind: 'p', text: l });
  }
  return (
    <View>
      {blocks.map((b, i) => {
        const last = i === blocks.length - 1;
        const tail = caret && last ? <Text style={{ color: c.blue }}> ▍</Text> : null;
        if (b.kind === 'h') return <Text key={i} style={s.h} numberOfLines={ALL}><Inline text={b.text} onCite={onCite} />{tail}</Text>;
        if (b.kind === 'p') return <Text key={i} style={s.p} numberOfLines={ALL}><Inline text={b.text} onCite={onCite} />{tail}</Text>;
        return (
          <View key={i} style={s.li}>
            <Text style={s.bullet}>{b.kind === 'ol' ? `${b.n}.` : '•'}</Text>
            <Text style={[s.p, { flex: 1, marginBottom: 2 }]} numberOfLines={ALL}><Inline text={b.text} onCite={onCite} />{tail}</Text>
          </View>
        );
      })}
      {caret && !blocks.length ? <Text style={{ color: c.blue }}>▍</Text> : null}
    </View>
  );
}

const s = StyleSheet.create({
  h: { fontSize: 17, lineHeight: 22, fontWeight: '600', color: c.text, marginTop: 10, marginBottom: 4 },
  p: { ...t.body, marginBottom: 8 },
  li: { flexDirection: 'row', gap: 6, paddingLeft: 2 },
  bullet: { ...t.body, width: 20, color: c.muted },
  cite: { color: c.blue, backgroundColor: c.blueSoft, fontSize: 13, fontWeight: '700' },
});
