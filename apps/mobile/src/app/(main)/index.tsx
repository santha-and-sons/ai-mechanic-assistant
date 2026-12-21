// Ask: the landing page (every new chat starts here: number plate at the top, a big glove-sized
// mic in the middle to say the vehicle, or type it), then a chat that streams the assistant's work
// (searches, notes, the answer as it is written), with its sources, follow-ups and questions.
import { router } from 'expo-router';
import { ComponentRef, useEffect, useRef, useState } from 'react';
import { Image, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import { ALL, AnswerText, visible } from '@/components/AnswerText';
import { Composer, ComposerHandle } from '@/components/Composer';
import { MenuButton } from '@/components/Menu';
import { Mic } from '@/components/Mic';
import { PlateLookup } from '@/components/Plate';
import { Sources } from '@/components/Sources';
import { Steps } from '@/components/Steps';
import { BarIcon, TopBar } from '@/components/TopBar';
import { VehicleResults } from '@/components/VehicleResults';
import { Vote } from '@/components/Vote';
import { Btn, Cell, ErrorText, Group, SearchField } from '@/components/ui';
import { api, streamAsk } from '@/lib/api';
import { getChat, saveChat } from '@/lib/chats';
import { useConfig } from '@/lib/config';
import { useAdding, useVehicleFind } from '@/lib/find';
import { pull, useFresh } from '@/lib/fresh';
import type { Photo } from '@/lib/photo';
import { setReader, useApp } from '@/lib/state';
import { c, t } from '@/lib/theme';
import type { Message } from '@/lib/types';

type Bot = Extract<Message, { role: 'bot' }>;

export default function Ask() {
  const { ready, vehicle, chatId, newChat } = useApp();
  const chatting = !!(ready && chatId);
  return (
    <View style={{ flex: 1, backgroundColor: chatting ? c.canvas : c.group }}>
      <TopBar bg={chatting ? c.canvas : c.group} line={chatting} title={chatting ? vehicle?.label : 'New chat'}
        left={<MenuButton />}
        right={chatting ? <BarIcon name="edit-square" label="New chat" onPress={newChat} />
                        : <BarIcon name="history" label="Chats" onPress={() => router.push('/history')} />} />
      {chatting ? <Chat key={chatId} /> : <Landing />}
    </View>
  );
}

// -- the landing page: which vehicle -----------------------------------------------------------
// Three ways in, simplest first: the number plate (top), the big mic (say "2012 Toyota Hilux"),
// or typing. Saying or typing shows the matches, in the app or to add; recent vehicles sit below.
function Landing() {
  const { choose, recent } = useApp();
  const [text, setText] = useState('');
  const [heard, setHeard] = useState('');   // words while the big mic listens
  const cfg = useConfig();
  const { found, busy, err, again } = useVehicleFind(text, 8);
  const adding = useAdding(again);

  // Back on this screen, back in the app, or swiped down: search again (vehicles being added move up).
  const fresh = useFresh(async () => { if (text.trim()) await again(); });

  // Typing or saying a vehicle shows its matches in place of the plate and the mic.
  const searching = !!text.trim();
  // A plate's result shows under the plate, partly below the screen: bring it up once it's there.
  const list = useRef<ComponentRef<typeof ScrollView>>(null);
  const plateTop = useRef(0);
  const showPlate = () => setTimeout(() => list.current?.scrollTo({ y: Math.max(0, plateTop.current - 8), animated: true }), 50);
  return (
    <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      <ScrollView ref={list} style={{ flex: 1 }} contentContainerStyle={{ paddingBottom: 40, flexGrow: 1 }} keyboardShouldPersistTaps="handled"
                  keyboardDismissMode="interactive" refreshControl={pull(fresh)}>
        {searching ? null : (
          <View>
            {cfg?.rego_lookup ? <View onLayout={(e) => { plateTop.current = e.nativeEvent.layout.y; }}><PlateLookup onPick={choose} onFound={showPlate} /></View> : null}
            <View style={s.micArea}>
              <Mic size="big" onText={setHeard} onDone={(said) => { setHeard(''); setText(said); }}
                   hint={heard ? `"${heard}"` : 'Tap and say the vehicle\nlike "2012 Toyota Hilux"'} />
            </View>
          </View>
        )}
        <View style={{ paddingHorizontal: 16, marginTop: searching ? 12 : 0 }}>
          <SearchField value={text} onChangeText={setText} placeholder="Or type year, make or model" onSubmitEditing={again}
                       accessibilityLabel="Find a vehicle" />
        </View>
        {searching ? <VehicleResults found={found} busy={busy} err={err} adding={adding} onPick={choose} /> : (
          recent.length ? (
            <Group title="Recent">
              {recent.slice(0, 3).map((v) => <Cell key={v.vehicle_id} title={v.label} chevron onPress={() => choose(v)} />)}
            </Group>
          ) : null
        )}
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

// -- step 2: the chat -------------------------------------------------------------------------
// Each chat is kept on the phone (lib/chats.ts), so it can be carried on from Chats or Continue.
function Chat() {
  const { vehicle, chatId } = useApp();
  const [msgs, setMsgs] = useState<Message[]>(() => (vehicle?.note ? [{ role: 'note', text: vehicle.note }] : []));
  const [sending, setSending] = useState(false);
  const composer = useRef<ComposerHandle>(null);
  const stopper = useRef<AbortController | null>(null);   // Stop: ends the answer being written
  const scroll = useRef<ComponentRef<typeof ScrollView>>(null);
  const answerTop = useRef(0);       // where the newest answer starts, to show its beginning when done
  const showStart = useRef(false);
  const reopened = useRef(false);    // a saved chat just opened: show it where it was left, at the newest answer

  const opened = useRef<Message[] | null>(null);  // as reopened: saving that again would only change its date
  useEffect(() => {   // reopening a chat: what was said
    if (chatId) getChat(chatId).then((ch) => {
      if (ch) { opened.current = ch.msgs.filter((m) => m.role !== 'note'); reopened.current = true; setMsgs(opened.current); }
    });
  }, [chatId]);

  useEffect(() => {   // kept after every finished answer
    const first = msgs.find((m) => m.role === 'user');
    if (!vehicle || !chatId || !first || msgs === opened.current || msgs.some((m) => m.role === 'bot' && m.live)) return;
    saveChat({ id: chatId, vehicle_id: vehicle.vehicle_id, label: vehicle.label, title: first.text, at: Date.now(), msgs }).catch(() => {});
  }, [msgs, vehicle, chatId]);

  const patch = (fn: (m: Bot) => Bot) => setMsgs((all) => {
    const i = all.length - 1;
    const last = all[i];
    return last && last.role === 'bot' ? [...all.slice(0, i), fn(last)] : all;
  });

  const send = async (question: string, photo: Photo | null = null) => {
    question = question.trim() || (photo ? "What's in this photo?" : '');
    if (!question || sending || !vehicle) return;
    composer.current?.clear(); setSending(true);
    const stop = new AbortController();
    stopper.current = stop;
    // Earlier answered exchanges go back to the server (it keeps no chat state), text only.
    const history: { role: string; text: string }[] = [];
    msgs.forEach((m, i) => {
      const next = msgs[i + 1];
      if (m.role === 'user' && next && next.role === 'bot' && !next.error && !next.live && !next.stopped && next.text)
        history.push({ role: 'user', text: m.text }, { role: 'assistant', text: next.text });
    });
    setMsgs((all) => [...all, { role: 'user', text: question, photo: photo?.uri }, { role: 'bot', live: true, steps: [], text: '' }]);
    const t0 = Date.now();
    try {
      await streamAsk({ vehicle_id: vehicle.vehicle_id, question, history: history.slice(-6), registered: vehicle.registered,
                        ...(photo ? { image: { data: photo.data, format: 'jpeg' } } : {}) }, (ev) => {
        if (ev.type === 'search') patch((m) => ({ ...m, steps: [...m.steps, { kind: 'search', i: ev.i, query: ev.query, state: 'run' }] }));
        else if (ev.type === 'found') patch((m) => ({ ...m, steps: m.steps.map((st) => st.kind === 'search' && st.i === ev.i ? { ...st, state: 'done', new: ev.new, pages: ev.pages } : st) }));
        else if (ev.type === 'skip') patch((m) => ({ ...m, steps: [...m.steps, { kind: 'skip', query: ev.query, reason: ev.reason }] }));
        else if (ev.type === 'text') patch((m) => ({ ...m, text: m.text + ev.delta }));
        else if (ev.type === 'thought') patch((m) => ({ ...m, steps: [...m.steps, { kind: 'thought', text: m.text.trim() }], text: '' }));
        else if (ev.type === 'ask') patch((m) => ({ ...m, ask: { question: ev.question, options: ev.options } }));
        else if (ev.type === 'error') throw new Error(ev.error);
        else if (ev.type === 'done') {
          const a = ev.answer;
          showStart.current = true;
          patch((m) => ({ ...m, live: false, text: a.answer, hits: a.hits, cited: a.cited, model: a.model, searches: a.searches,
                          followups: a.followups ?? [], ask: a.ask ?? null, secs: (Date.now() - t0) / 1000 }));
        }
      }, stop.signal);
    } catch (e) {
      if (stop.signal.aborted) patch((m) => ({ ...m, live: false, stopped: true, text: visible(m.text) }));
      else patch((m) => ({ ...m, live: false, error: (e as Error).message }));
    } finally {
      if (stopper.current === stop) stopper.current = null;
      setSending(false);
    }
  };
  const stopAnswer = () => stopper.current?.abort();
  useEffect(() => () => stopper.current?.abort(), []);   // leaving the chat stops its answer

  // A failed answer (no connection, Bedrock busy…): ask the same question again without retyping it.
  const retry = () => {
    const q = msgs[msgs.length - 2];
    if (q?.role !== 'user' || sending) return;
    setMsgs((all) => all.slice(0, -2));
    send(q.text);   // a photo isn't sent again: it went with the first try
  };

  // A thumbs up / down on answer i (a thumbs down then offers a note: comment undefined = not written yet).
  const vote = (i: number, v: 'up' | 'down', comment?: string) => {
    const m = msgs[i];
    if (m?.role !== 'bot' || !vehicle) return;
    const fid = m.fid ?? Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
    const set = (p: Partial<Bot>) => setMsgs((all) => all.map((x, j) => (j === i && x.role === 'bot' ? { ...x, ...p } : x)));
    set({ fid, vote: v, comment: comment ?? '', why: v === 'down' && comment === undefined, voteErr: '' });
    if (v === 'down' && comment === undefined && i === msgs.length - 1)   // bring the note box into view
      setTimeout(() => scroll.current?.scrollToEnd({ animated: true }), 50);
    if (v === 'down' && comment === '') return;   // the note was left empty: the thumbs down already went
    const q = msgs[i - 1];
    const history: { role: string; text: string }[] = [];
    msgs.slice(0, i - 1).forEach((x, j) => {
      const next = msgs[j + 1];
      if (x.role === 'user' && next?.role === 'bot' && next.text) history.push({ role: 'user', text: x.text }, { role: 'assistant', text: next.text });
    });
    const cited = new Set(m.cited ?? []);
    api('/api/feedback?client=ios', { method: 'POST', body: {
      id: fid, vote: v, comment: comment ?? '', vehicle_id: vehicle.vehicle_id, vehicle: vehicle.label,
      question: q?.role === 'user' ? q.text : '', answer: m.text, history: history.slice(-6), model: m.model ?? '',
      sources: (m.hits ?? []).map((h) => ({ n: h.n, page_key: h.page_key, title: `${h.section} / ${h.title}`, cited: cited.has(h.n) })),
    } }).catch((e: Error) => set({ voteErr: `Could not save your vote: ${e.message}` }));
  };

  const openHit = (m: Bot, n: number) => {
    const h = m.hits?.find((x) => x.n === n);
    if (!h || !vehicle) return;
    const cited = new Set(m.cited ?? []);
    setReader({
      vehicle, ref: { key: h.page_key }, passage: h.text, label: `Source [${n}]`,
      sources: [...(m.hits ?? [])].sort((a, b) => Number(cited.has(b.n)) - Number(cited.has(a.n)) || a.n - b.n).map((x) => ({
        n: x.n, key: x.page_key, text: x.text, title: `${x.section} / ${x.title}`, cited: cited.has(x.n),
        name: x.section.split(' / ').slice(-2).join(' / ') + (x.kind === 'labor' ? ` · ${x.title}` : ''),
      })),
    });
    router.push('/reader');
  };

  return (
    <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined} keyboardVerticalOffset={0}>
      <ScrollView ref={scroll} style={{ flex: 1 }} contentContainerStyle={{ padding: 16, paddingBottom: 24 }}
        onContentSizeChange={() => {
          // While an answer streams, follow it; once it is done, show its start (it may be long).
          if (showStart.current) { showStart.current = false; scroll.current?.scrollTo({ y: Math.max(0, answerTop.current - 8), animated: true }); }
          else if (msgs.some((m) => m.role === 'bot' && m.live) || msgs[msgs.length - 1]?.role === 'user') scroll.current?.scrollToEnd({ animated: true });
        }} keyboardShouldPersistTaps="handled" keyboardDismissMode="interactive">
        {!msgs.length ? <Text style={s.empty}>Ask anything about this vehicle: specs, procedures, wiring, labour times.</Text> : null}
        {msgs.map((m, i) => {
          if (m.role === 'note') return <Text key={i} style={s.note} numberOfLines={ALL}>{m.text}</Text>;
          if (m.role === 'user') return (
            <View key={i} style={s.userRow}>
              {m.photo ? <Image source={{ uri: m.photo }} style={s.userPhoto} accessibilityLabel="Photo sent" /> : null}
              <Text style={s.user} numberOfLines={ALL}>{m.text}</Text>
            </View>
          );
          const latest = i === msgs.length - 1;
          return (
            <View key={i} onLayout={latest ? (e) => {
              answerTop.current = e.nativeEvent.layout.y;
              if (reopened.current) {   // measured only now, so scroll from here rather than on content size
                reopened.current = false;
                const y = Math.max(0, answerTop.current - 8);
                requestAnimationFrame(() => scroll.current?.scrollTo({ y, animated: false }));
              }
            } : undefined}>
              <BotMsg m={m} latest={latest} onCite={(n) => openHit(m, n)} onSay={send} onRetry={retry} />
              {!m.live && !m.error && !m.stopped && !m.ask && m.text ? <Vote m={m} onVote={(v, note) => vote(i, v, note)} /> : null}
            </View>
          );
        })}
      </ScrollView>
      <Composer ref={composer} busy={sending} onSend={send} onStop={stopAnswer}
                placeholder={msgs.some((m) => m.role === 'user') ? 'Ask a follow-up' : 'Ask about this vehicle'} />
    </KeyboardAvoidingView>
  );
}

function BotMsg({ m, latest, onCite, onSay, onRetry }: {
  m: Bot; latest: boolean; onCite: (n: number) => void; onSay: (q: string) => void; onRetry: () => void;
}) {
  const cited = new Set(m.cited ?? []);
  const hits = m.hits ?? [];
  const main = cited.size ? hits.filter((h) => cited.has(h.n)) : hits;
  return (
    <View style={s.msg}>
      <Steps m={m} onPage={onCite} />
      {m.error ? (
        <View style={{ alignItems: 'flex-start' }}>
          <ErrorText>{m.error}</ErrorText>
          {latest ? <Btn ghost title="Try again" onPress={onRetry} /> : null}
        </View>
      ) : <AnswerText text={m.live ? visible(m.text) : m.text} onCite={onCite} caret={m.live && !!m.text} />}
      {m.stopped ? <Text style={s.stopped}>{m.text ? 'Stopped' : 'Stopped before it answered.'}</Text> : null}
      {latest && !m.live && m.ask?.options.length ? (
        <View style={s.wrap}>
          {m.ask.options.map((o) => <Pressable key={o} onPress={() => onSay(o)} style={s.choice}><Text style={s.choiceText}>{o}</Text></Pressable>)}
          <Text style={t.small}>or type your answer</Text>
        </View>
      ) : null}
      {latest && !m.live && m.followups?.length ? (
        <View style={s.wrap}>
          {m.followups.map((f) => (
            <Pressable key={f} onPress={() => onSay(f)} style={({ pressed }) => [s.fchip, pressed && { backgroundColor: c.rowHover }]}>
              <Text style={s.fchipText}>{f}</Text>
            </Pressable>
          ))}
        </View>
      ) : null}
      {!m.live && !m.stopped && !m.ask && main.length ? <Sources hits={main} cited={cited} onOpen={onCite} /> : null}
    </View>
  );
}

const s = StyleSheet.create({
  micArea: { alignItems: 'center', paddingHorizontal: 16, paddingTop: 32, paddingBottom: 28 },
  stopped: { ...t.small, fontSize: 14, marginTop: 4 },
  userPhoto: { width: 180, height: 180, borderRadius: 14, marginBottom: 6, backgroundColor: c.fill },
  empty: { ...t.small, fontSize: 15, textAlign: 'center', marginTop: 32, marginHorizontal: 32 },
  note: { backgroundColor: c.warnBg, color: c.warn, padding: 10, borderRadius: 10, fontSize: 14, lineHeight: 19, marginBottom: 12, overflow: 'hidden' },
  msg: { marginBottom: 20 },
  userRow: { alignItems: 'flex-end', marginBottom: 14, marginLeft: 48 },
  user: { fontSize: 16, lineHeight: 21, color: '#fff', backgroundColor: c.blue, borderRadius: 18, paddingHorizontal: 14, paddingVertical: 9, overflow: 'hidden' },
  wrap: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginTop: 10 },
  choice: { borderWidth: 1, borderColor: c.blue, borderRadius: 18, paddingHorizontal: 14, paddingVertical: 8 },
  choiceText: { color: c.blue, fontWeight: '600', fontSize: 15, lineHeight: 20 },
  fchip: { backgroundColor: c.fill, borderRadius: 16, paddingHorizontal: 12, paddingVertical: 7 },
  fchipText: { fontSize: 14, lineHeight: 19, color: c.text },
});
