// The manual pages an answer used, as cards: the page's name, where it sits in the manual, a few
// lines of the passage itself, and "View page" — so it's plain they open the manual. The numbers
// match the [n] marks in the answer. Until a source has been opened once, a hint says to tap one.
import { MaterialIcons } from '@expo/vector-icons';
import { useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { useHint } from '@/lib/hints';
import { c } from '@/lib/theme';
import type { Hit } from '@/lib/types';

/** The nearest folder that says more than the page's own title: "Rear Brake Flexible Hose" for an
 *  "Installation" page filed under …/Rear Brake Flexible Hose/Installation, so same-titled sources differ. */
export function place(h: Pick<Hit, 'section' | 'title'>) {
  const own = h.title.replace(/\s*\(part \d+ of \d+\)$/i, '').toLowerCase();
  const parts = h.section.split(' / ').filter(Boolean);
  while (parts.length > 1 && parts[parts.length - 1].toLowerCase() === own) parts.pop();
  return parts[parts.length - 1] ?? '';
}

/** A few readable words from the passage: no Markdown, table rules or a repeat of the page title. */
export function excerpt(h: Pick<Hit, 'text' | 'title'>, max = 170) {
  let x = (h.text || '')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')      // pictures
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')    // links
    .replace(/^[#>\s]+/gm, '')                  // headings, quotes
    .replace(/\|?\s*:?-{3,}:?\s*/g, ' ')        // table rules
    .replace(/[|*_`]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  const title = h.title.replace(/\s*\(part \d+ of \d+\)$/i, '').trim();
  if (title && x.toLowerCase().startsWith(title.toLowerCase())) x = x.slice(title.length).replace(/^[\s:.\-–]+/, '');
  if (x.length > max) x = x.slice(0, max).replace(/\s+\S*$/, '') + '…';
  return x;
}

export function Sources({ hits, cited, onOpen }: { hits: Hit[]; cited: Set<number>; onOpen: (n: number) => void }) {
  const [more, setMore] = useState(false);
  const [hint, seen] = useHint('sources');
  if (!hits.length) return null;
  const shown = more ? hits : hits.slice(0, 3);
  const open = (n: number) => { seen(); onOpen(n); };
  return (
    <View style={s.wrap}>
      <View style={s.head}>
        <MaterialIcons name="menu-book" size={16} color={c.muted} />
        <Text style={s.headText}>{cited.size ? 'From the manual' : 'Pages searched'}</Text>
      </View>
      {hint ? <Text style={s.hint}>Tap a source to see the manual page it came from.</Text> : null}
      {shown.map((h) => (
        <Pressable key={h.n} accessibilityRole="button" accessibilityLabel={`Source ${h.n}: ${h.title}. View the manual page`}
          onPress={() => open(h.n)} style={({ pressed }) => [s.card, pressed && { backgroundColor: c.rowHover }]}>
          <View style={s.badge}><Text style={s.badgeText} maxFontSizeMultiplier={1.3}>{h.n}</Text></View>
          <View style={{ flex: 1 }}>
            <Text style={s.title} numberOfLines={2}>{h.title}</Text>
            {place(h) ? <Text style={s.place} numberOfLines={1}>{place(h)}</Text> : null}
            {excerpt(h) ? <Text style={s.quote} numberOfLines={3}>{excerpt(h)}</Text> : null}
            <View style={s.view}>
              <Text style={s.viewText}>View page</Text>
              <MaterialIcons name="chevron-right" size={18} color={c.blue} />
            </View>
          </View>
        </Pressable>
      ))}
      {hits.length > 3 ? (
        <Pressable onPress={() => setMore(!more)} hitSlop={8} style={{ alignSelf: 'flex-start', paddingVertical: 6 }}>
          <Text style={s.moreText}>{more ? 'Show fewer' : `Show ${hits.length - 3} more`}</Text>
        </Pressable>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  wrap: { marginTop: 12, gap: 8 },
  head: { flexDirection: 'row', alignItems: 'center', gap: 6 },
  headText: { fontSize: 13, lineHeight: 18, fontWeight: '600', color: c.muted },
  hint: { fontSize: 14, lineHeight: 19, color: c.blue },
  card: { flexDirection: 'row', gap: 10, backgroundColor: c.fill, borderRadius: 12, padding: 12 },
  badge: { minWidth: 24, height: 24, borderRadius: 12, paddingHorizontal: 5, backgroundColor: c.blue, alignItems: 'center', justifyContent: 'center' },
  badgeText: { color: '#fff', fontSize: 13, lineHeight: 18, fontWeight: '700' },
  title: { fontSize: 15, lineHeight: 20, fontWeight: '600', color: c.text },
  place: { fontSize: 13, lineHeight: 18, color: c.muted, marginTop: 1 },
  quote: { fontSize: 14, lineHeight: 19, color: c.text2, marginTop: 6 },
  view: { flexDirection: 'row', alignItems: 'center', marginTop: 6 },
  viewText: { fontSize: 15, lineHeight: 20, fontWeight: '600', color: c.blue },
  moreText: { fontSize: 15, lineHeight: 20, color: c.blue, fontWeight: '500' },
});
