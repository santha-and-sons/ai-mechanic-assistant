// What the assistant is doing, live: searches (with the pages found), its notes between
// searches, reading and writing. Folds into a one-line summary once the answer is done.
import { useEffect, useState } from 'react';
import { Animated, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import { c, t } from '@/lib/theme';
import type { Message, Page, Step } from '@/lib/types';

type Bot = Extract<Message, { role: 'bot' }>;

function Pulse() {
  const [a] = useState(() => new Animated.Value(0));
  useEffect(() => {
    const loop = Animated.loop(Animated.sequence([
      Animated.timing(a, { toValue: 1, duration: 700, useNativeDriver: true }),
      Animated.timing(a, { toValue: 0, duration: 700, useNativeDriver: true }),
    ]));
    loop.start();
    return () => loop.stop();
  }, [a]);
  return <Animated.View style={[s.node, s.run, { opacity: a.interpolate({ inputRange: [0, 1], outputRange: [1, 0.35] }) }]} />;
}

const pageName = (p: Page) => (p.section && (p.kind === 'labor' || p.title.length < 18) ? `${p.section} · ` : '') + p.title;

function StepRow({ step, onPage }: { step: Step; onPage?: (n: number) => void }) {
  if (step.kind === 'thought') {
    return (
      <View style={s.step}>
        <View style={[s.node, s.diamond]} />
        <Text style={t.caps}>Thinking</Text>
        <Text style={s.thought}>{step.text}</Text>
      </View>
    );
  }
  if (step.kind === 'skip') {
    return (
      <View style={s.step}>
        <View style={[s.node, s.hollow]} />
        <Text style={t.caps}>{step.reason === 'limit' ? 'Search limit reached' : 'Skipped a repeat search'}</Text>
        <Text style={s.query}>⌕ {step.query}</Text>
      </View>
    );
  }
  const done = step.state === 'done';
  const pages = step.pages ?? [];
  return (
    <View style={s.step}>
      {done ? <View style={s.node} /> : <Pulse />}
      <Text style={[t.caps, !done && { color: c.blue }]}>
        {done ? 'Searched the manual' : 'Searching the manual'}
        {done ? <Text style={s.count}>  {step.new ? `${step.new} new passage${step.new > 1 ? 's' : ''}` : 'nothing new'}</Text> : null}
      </Text>
      <Text style={s.query}>⌕ {step.query}</Text>
      {done && pages.length ? (
        <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ marginTop: 4 }}>
          {pages.slice(0, 6).map((p) => (
            <Pressable key={p.n} onPress={() => onPage?.(p.n)} style={[s.chip, p.kind === 'labor' && s.labour]}>
              <Text style={s.chipText} numberOfLines={1}>{pageName(p)}</Text>
            </Pressable>
          ))}
          {pages.length > 6 ? <Text style={[s.chipText, s.more]}>+{pages.length - 6} more</Text> : null}
        </ScrollView>
      ) : null}
    </View>
  );
}

function nowLabel(m: Bot): string {
  if (!m.live) return '';
  const last = m.steps[m.steps.length - 1];
  if (m.text) return 'Writing the answer';
  if (last && last.kind === 'search' && last.state === 'run') return '';
  if (last && (last.kind === 'search' || last.kind === 'skip')) {
    const n = m.steps.reduce((a, x) => a + (x.kind === 'search' ? x.new ?? 0 : 0), 0);
    return `Reading ${n} passage${n === 1 ? '' : 's'}`;
  }
  if (last && last.kind === 'thought') return 'Deciding what to look for';
  return 'Reading the question';
}

export function Steps({ m, onPage }: { m: Bot; onPage?: (n: number) => void }) {
  const [open, setOpen] = useState(false);
  const now = nowLabel(m);
  const list = (
    <View style={s.list}>
      <View style={s.rail} />
      {m.steps.map((st, i) => <StepRow key={i} step={st} onPage={onPage} />)}
      {now ? (
        <View style={s.step}>
          <Pulse />
          <Text style={[t.caps, { color: c.blue }]}>{now}</Text>
        </View>
      ) : null}
    </View>
  );
  if (m.live) return list;
  if (!m.steps.length) return null;
  const n = m.searches?.length ?? m.steps.filter((x) => x.kind === 'search').length;
  const read = m.hits?.length ?? 0;
  return (
    <View>
      <Pressable onPress={() => setOpen(!open)} style={s.summary}>
        <Text style={s.summaryText}>{open ? '▾' : '▸'}  Searched {n}× · read {read} passage{read === 1 ? '' : 's'}{m.secs ? ` · ${m.secs.toFixed(1)} s` : ''}</Text>
      </Pressable>
      {open ? list : null}
    </View>
  );
}

const s = StyleSheet.create({
  list: { paddingLeft: 22, marginVertical: 6 },
  rail: { position: 'absolute', left: 5, top: 8, bottom: 8, width: 1, backgroundColor: c.line },
  step: { marginBottom: 10 },
  node: { position: 'absolute', left: -22, top: 3, width: 11, height: 11, borderRadius: 6, backgroundColor: c.blue, borderWidth: 2, borderColor: c.blue },
  run: { backgroundColor: '#fff' },
  hollow: { backgroundColor: '#fff', borderColor: c.line },
  diamond: { width: 9, height: 9, left: -21, top: 3, backgroundColor: '#fff', borderWidth: 1, borderColor: c.muted, transform: [{ rotate: '45deg' }] },
  count: { color: c.text, fontWeight: '600', textTransform: 'none', letterSpacing: 0 },
  query: { fontSize: 14, lineHeight: 19, color: c.text, marginTop: 1 },
  thought: { fontSize: 14, lineHeight: 19, color: '#555', fontStyle: 'italic', marginTop: 1 },
  chip: { backgroundColor: c.fill, borderRadius: 10, paddingHorizontal: 9, paddingVertical: 3, marginRight: 6, maxWidth: 230 },
  labour: { borderLeftWidth: 3, borderLeftColor: c.blue },
  chipText: { fontSize: 12, lineHeight: 16, color: c.text },
  more: { color: c.muted, paddingVertical: 3 },
  summary: { alignSelf: 'flex-start', backgroundColor: c.fill, borderRadius: 12, paddingHorizontal: 10, paddingVertical: 4, marginVertical: 6 },
  summaryText: { fontSize: 13, lineHeight: 18, color: c.muted },
});
