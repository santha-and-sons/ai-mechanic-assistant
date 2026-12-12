// Ask: "What vehicle are you working on?" first, then a chat that streams the assistant's work
// (searches, notes, the answer as it is written), with its sources, follow-ups and questions.
import { MaterialIcons } from '@expo/vector-icons';
import { router } from 'expo-router';
import { ComponentRef, useCallback, useEffect, useRef, useState } from 'react';
import { Keyboard, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';

import { AirpodsBar } from '@/components/AirpodsBar';
import { AnswerText, visible } from '@/components/AnswerText';
import { Mic, MicHandle } from '@/components/Mic';
import { PlateLookup, usePlateLookupOn } from '@/components/Plate';
import { Steps } from '@/components/Steps';
import { BarIcon, TopBar } from '@/components/TopBar';
import { Vote } from '@/components/Vote';
import { Btn, Caps, ErrorText, Field, Loading, Status } from '@/components/ui';
import { useAirpods, type VoiceAnswer } from '@/lib/airpods';
import { api, q, streamAsk } from '@/lib/api';
import { getChat, saveChat } from '@/lib/chats';
import { pull, useFresh } from '@/lib/fresh';
import { setReader, useApp } from '@/lib/state';
import { c, t } from '@/lib/theme';
import type { Hit, Message, Vehicle } from '@/lib/types';

type Bot = Extract<Message, { role: 'bot' }>;

export default function Ask() {
  const { ready, vehicle, chatId, newChat } = useApp();
  const voice = useAirpods();
  return (
    <View style={{ flex: 1, backgroundColor: c.canvas }}>
      <TopBar right={
        <>
          {ready && vehicle ? <Text style={s.veh} numberOfLines={1} maxFontSizeMultiplier={1.3}>{vehicle.label}</Text> : null}
          {voice.available ? (
            <BarIcon name={voice.phase === 'off' ? 'headset' : 'headset-mic'} label={voice.phase === 'off' ? 'Start AirPods mode' : 'Stop AirPods mode'}
                     active={voice.phase !== 'off'} onPress={voice.phase === 'off' ? voice.start : voice.stop} />
          ) : null}
          <BarIcon name="history" label="Chats" onPress={() => router.push('/history')} />
          {ready ? <BarIcon name="add-comment" label="New chat" onPress={newChat} /> : null}
        </>
      } />
      {ready && chatId ? <Chat key={chatId} /> : <VehicleStep />}
    </View>
  );
}

// -- step 1: the vehicle ----------------------------------------------------------------------
function VehicleStep() {
  const { choose } = useApp();
  const [text, setText] = useState('');
  const [have, setHave] = useState<Vehicle[]>([]);
  const [more, setMore] = useState<Vehicle[]>([]);
  const [note, setNote] = useState(''); // how loosely the catalogue read the words, e.g. a typo corrected
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [catalogueOn, setCatalogueOn] = useState(false);
  const [tick, setTick] = useState(0); // bumped to check again on vehicles being added
  const plateOn = usePlateLookupOn();

  useEffect(() => {
    api<{ catalogue: boolean }>('/api/config').then((c) => setCatalogueOn(!!c.catalogue)).catch(() => {});
  }, []);

  const search = useCallback(async (query: string): Promise<boolean> => {
    if (!query.trim()) { setHave([]); setMore([]); setNote(''); return false; }
    setBusy(true); setErr('');
    try {
      const [h, m] = await Promise.all([
        api<{ vehicles: Vehicle[] }>('/api/vehicles' + q({ q: query, limit: 8 })),
        catalogueOn ? api<{ vehicles: Vehicle[]; note?: string }>('/api/catalogue' + q({ q: query, limit: 8 })).catch(() => ({ vehicles: [] as Vehicle[], note: '' })) : { vehicles: [] as Vehicle[], note: '' },
      ]);
      const ids = new Set(h.vehicles.map((v) => v.vehicle_id));
      const add = m.vehicles.filter((v) => !ids.has(v.vehicle_id) && v.status !== 'indexed');
      setHave(h.vehicles); setMore(add); setNote(m.note || '');
      return add.some((v) => v.status === 'queued' || v.status === 'indexing'); // being added: check back
    } catch (e) { setErr((e as Error).message); return false; }
    finally { setBusy(false); }
  }, [catalogueOn]);

  useEffect(() => {
    let again: ReturnType<typeof setTimeout> | undefined;
    const id = setTimeout(async () => {
      if (await search(text)) again = setTimeout(() => setTick((n) => n + 1), 5000);
    }, tick ? 0 : 300);
    return () => { clearTimeout(id); clearTimeout(again); };
  }, [text, search, tick]);

  // Back on this screen, back in the app, or swiped down: the vehicles' progress again.
  const fresh = useFresh(async () => {
    if (await search(text)) setTick((n) => n + 1);  // keep checking until they are added
  });

  const add = async (id: string) => {
    try { await api('/api/catalogue/index', { method: 'POST', body: { vehicle_ids: [id] } }); setTick((n) => n + 1); }
    catch (e) { setErr((e as Error).message); }
  };

  // Nothing typed: the number plate in the middle. Typing a make and model below takes its place.
  const showPlate = plateOn && !text.trim();
  return (
    <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
    <ScrollView style={{ flex: 1 }} contentContainerStyle={showPlate ? s.middle : { padding: 16 }} keyboardShouldPersistTaps="handled"
                keyboardDismissMode="interactive" refreshControl={pull(fresh)}>
      {showPlate ? <PlateLookup onPick={choose} /> : null}
      {busy && !have.length && !more.length ? <Loading /> : null}
      <ErrorText>{err}</ErrorText>
      {have.length ? <Caps style={s.sect}>In the app</Caps> : null}
      {have.map((v) => (
        <Pressable key={v.vehicle_id} onPress={() => choose({ vehicle_id: v.vehicle_id, label: v.label })} style={s.res}>
          <Text style={t.body}>{v.label}</Text>
        </Pressable>
      ))}
      {more.length ? <Caps style={s.sect}>Can be added from the LEMON manuals</Caps> : null}
      {more.length && note ? <Text style={[t.small, { marginBottom: 4 }]}>{note}</Text> : null}
      {more.map((v) => {
        const going = v.status === 'queued' || v.status === 'indexing';
        return (
          <View key={v.vehicle_id} style={[s.res, s.resRow]}>
            <Text style={[t.body, { flex: 1 }]}>{v.label}</Text>
            {going ? <Status status="indexing" label={v.stage || 'Indexing'} /> : <Btn ghost small title="Add" onPress={() => add(v.vehicle_id)} />}
          </View>
        );
      })}
      {text.trim() && !busy && !have.length && !more.length ? (
        <Text style={[t.small, { marginTop: 12 }]}>No vehicle matches. LEMON has US-market models; for others, upload the manual in Upload.</Text>
      ) : null}
    </ScrollView>
      <AirpodsBar />
      <View style={s.compose}>
        <Field style={[s.input, { minHeight: 42 }]} value={text} onChangeText={setText} placeholder="Vehicle: year, make, model"
               autoCorrect={false} returnKeyType="search" onSubmitEditing={() => search(text)} />
        <Mic onText={setText} />
        {text.trim() ? (
          <Pressable accessibilityRole="button" accessibilityLabel="Search" onPress={() => { Keyboard.dismiss(); search(text); }}
            style={({ pressed }) => [s.send, pressed && { backgroundColor: c.blueHover }]}>
            <MaterialIcons name="arrow-upward" size={22} color="#fff" />
          </Pressable>
        ) : null}
      </View>
    </KeyboardAvoidingView>
  );
}

// -- step 2: the chat -------------------------------------------------------------------------
// Each chat is kept on the phone (lib/chats.ts), so it can be carried on from Chats or Continue.
function Chat() {
  const { vehicle, chatId } = useApp();
  const [msgs, setMsgs] = useState<Message[]>(() => (vehicle?.note ? [{ role: 'note', text: vehicle.note }] : []));
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);
  const input = useRef<TextInput>(null);
  const mic = useRef<MicHandle>(null);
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

  const send = async (question: string): Promise<VoiceAnswer> => {
    question = question.trim();
    if (!question || sending || !vehicle) return { text: '', error: sending ? 'Still answering the last question.' : 'No question.', sources: [] };
    // Clear the box for good: stop the microphone first (its last words would fill it again), and
    // clear the native field too (an iOS multiline field can keep or restore text, e.g. dictation).
    mic.current?.cancel();
    setText(''); input.current?.clear(); setSending(true);
    // Earlier answered exchanges go back to the server (it keeps no chat state), text only.
    const history: { role: string; text: string }[] = [];
    msgs.forEach((m, i) => {
      const next = msgs[i + 1];
      if (m.role === 'user' && next && next.role === 'bot' && !next.error && !next.live && next.text)
        history.push({ role: 'user', text: m.text }, { role: 'assistant', text: next.text });
    });
    setMsgs((all) => [...all, { role: 'user', text: question }, { role: 'bot', live: true, steps: [], text: '' }]);
    const t0 = Date.now();
    let result: VoiceAnswer = { text: '', error: 'No answer came back.', sources: [] };
    try {
      await streamAsk({ vehicle_id: vehicle.vehicle_id, question, history: history.slice(-6), registered: vehicle.registered }, (ev) => {
        if (ev.type === 'search') patch((m) => ({ ...m, steps: [...m.steps, { kind: 'search', i: ev.i, query: ev.query, state: 'run' }] }));
        else if (ev.type === 'found') patch((m) => ({ ...m, steps: m.steps.map((st) => st.kind === 'search' && st.i === ev.i ? { ...st, state: 'done', new: ev.new, pages: ev.pages } : st) }));
        else if (ev.type === 'skip') patch((m) => ({ ...m, steps: [...m.steps, { kind: 'skip', query: ev.query, reason: ev.reason }] }));
        else if (ev.type === 'text') patch((m) => ({ ...m, text: m.text + ev.delta }));
        else if (ev.type === 'thought') patch((m) => ({ ...m, steps: [...m.steps, { kind: 'thought', text: m.text.trim() }], text: '' }));
        else if (ev.type === 'ask') patch((m) => ({ ...m, ask: { question: ev.question, options: ev.options } }));
        else if (ev.type === 'error') throw new Error(ev.error);
        else if (ev.type === 'done') {
          const a = ev.answer;
          const cited = new Set(a.cited ?? []);
          result = { text: a.answer, ask: a.ask ?? null, sources: (a.hits ?? []).filter((h) => cited.has(h.n)).map(spoken) };
          showStart.current = true;
          patch((m) => ({ ...m, live: false, text: a.answer, hits: a.hits, cited: a.cited, model: a.model, searches: a.searches,
                          followups: a.followups ?? [], ask: a.ask ?? null, secs: (Date.now() - t0) / 1000 }));
        }
      });
    } catch (e) {
      patch((m) => ({ ...m, live: false, error: (e as Error).message }));
      result = { text: '', error: (e as Error).message, sources: [] };
    } finally {
      setSending(false);
    }
    return result;
  };

  // AirPods mode asks through this chat, exactly as typing does, and can vote on the latest answer.
  const voice = useAirpods();
  const sendRef = useRef(send);
  sendRef.current = send;
  const voteRef = useRef<(v: 'up' | 'down') => boolean>(() => false);
  useEffect(() => {
    voice.registerChat({ ask: (q) => sendRef.current(q), vote: (v) => voteRef.current(v) });
    return () => voice.registerChat(null);
  }, [voice.registerChat]); // eslint-disable-line react-hooks/exhaustive-deps

  // A failed answer (no connection, Bedrock busy…): ask the same question again without retyping it.
  const retry = () => {
    const q = msgs[msgs.length - 2];
    if (q?.role !== 'user' || sending) return;
    setMsgs((all) => all.slice(0, -2));
    send(q.text);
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

  voteRef.current = (v) => {
    const i = msgs.map((m, j) => (m.role === 'bot' && !m.live && !m.error && !m.ask && m.text ? j : -1)).filter((j) => j >= 0).pop();
    if (i === undefined) return false;
    vote(i, v);
    return true;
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
          if (m.role === 'note') return <Text key={i} style={s.note}>{m.text}</Text>;
          if (m.role === 'user') return (
            <View key={i} style={s.msg}><Caps>You</Caps><Text style={s.user}>{m.text}</Text></View>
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
              {!m.live && !m.error && !m.ask && m.text ? <Vote m={m} onVote={(v, note) => vote(i, v, note)} /> : null}
            </View>
          );
        })}
      </ScrollView>
      <AirpodsBar />
      <View style={s.compose}>
        <Field ref={input} style={s.input} value={text} onChangeText={setText} multiline
               placeholder={msgs.some((m) => m.role === 'user') ? 'Continue the chat' : 'Chat about this vehicle'} />
        <Mic ref={mic} base="" onText={setText} onDone={(said) => { send(said); }} />
        <Pressable accessibilityRole="button" accessibilityLabel="Send" onPress={() => send(text)} disabled={sending || !text.trim()}
          style={({ pressed }) => [s.send, (sending || !text.trim()) && { backgroundColor: '#9fbfdc' }, pressed && { backgroundColor: c.blueHover }]}>
          <MaterialIcons name="arrow-upward" size={22} color="#fff" />
        </Pressable>
      </View>
    </KeyboardAvoidingView>
  );
}

/** The nearest folder that says more than the page's own title: "Rear Brake Flexible Hose" for an
 *  "Installation" page filed under …/Rear Brake Flexible Hose/Installation, so same-titled sources differ. */
function place(h: Pick<Hit, 'section' | 'title'>) {
  const own = h.title.replace(/\s*\(part \d+ of \d+\)$/i, '').toLowerCase();
  const parts = h.section.split(' / ').filter(Boolean);
  while (parts.length > 1 && parts[parts.length - 1].toLowerCase() === own) parts.pop();
  return parts[parts.length - 1] ?? '';
}

/** A source as it is read out: "Front Axle, Installation". */
function spoken(h: Pick<Hit, 'section' | 'title'>) {
  const p = place(h);
  return p ? `${p}, ${h.title}` : h.title;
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
      {latest && !m.live && m.ask?.options.length ? (
        <View style={s.wrap}>
          {m.ask.options.map((o) => <Pressable key={o} onPress={() => onSay(o)} style={s.choice}><Text style={s.choiceText}>{o}</Text></Pressable>)}
          <Text style={t.small}>or type your answer</Text>
        </View>
      ) : null}
      {latest && !m.live && m.followups?.length ? (
        <View style={s.wrap}>
          <Text style={t.small}>Ask next:</Text>
          {m.followups.map((f) => <Pressable key={f} onPress={() => onSay(f)} style={s.fchip}><Text style={{ fontSize: 13 }}>{f}</Text></Pressable>)}
        </View>
      ) : null}
      {!m.live && !m.ask && main.length ? (
        <View style={s.sources}>
          <Caps>{cited.size ? 'Cited' : 'Searched'}</Caps>
          {main.map((h: Hit) => (
            <Pressable key={h.n} onPress={() => onCite(h.n)} style={s.srcRow}>
              <Text style={s.srcN}> {h.n} </Text>
              <Text style={[t.small, { flex: 1, color: c.text }]} numberOfLines={2}>
                {place(h)} / <Text style={{ fontWeight: '700' }}>{h.title}</Text>
              </Text>
            </Pressable>
          ))}
        </View>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  sect: { marginTop: 18, marginBottom: 4 },
  res: { paddingVertical: 11, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: c.line },
  resRow: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  veh: { color: '#bdbdbd', fontSize: 12, flexShrink: 1, marginRight: 4 },
  empty: { ...t.small, textAlign: 'center', marginTop: 24, marginHorizontal: 24 },
  note: { backgroundColor: c.warnBg, color: c.warn, padding: 8, fontSize: 13, marginBottom: 8 },
  msg: { marginBottom: 16 },
  user: { ...t.body, backgroundColor: '#f2f2f2', padding: 10, borderLeftWidth: 3, borderLeftColor: '#9e9e9e', marginTop: 3 },
  wrap: { flexDirection: 'row', flexWrap: 'wrap', gap: 6, alignItems: 'center', marginTop: 6 },
  choice: { borderWidth: 1, borderColor: c.blue, paddingHorizontal: 12, paddingVertical: 7 },
  choiceText: { color: c.blue, fontWeight: '700', fontSize: 14 },
  fchip: { borderWidth: 1, borderColor: c.line, backgroundColor: c.paper, paddingHorizontal: 9, paddingVertical: 5 },
  sources: { marginTop: 8, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: c.lineSoft, paddingTop: 6 },
  srcRow: { flexDirection: 'row', gap: 6, alignItems: 'flex-start', paddingVertical: 5 },
  srcN: { color: '#fff', backgroundColor: c.blue, fontSize: 12, fontWeight: '700' },
  compose: { flexDirection: 'row', gap: 8, alignItems: 'flex-end', padding: 10, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: c.line, backgroundColor: '#fff' },
  input: { flex: 1, maxHeight: 120, minHeight: 42, paddingTop: 11, paddingBottom: 11 },
  middle: { flexGrow: 1, justifyContent: 'center', padding: 16, paddingBottom: 60 },
  send: { width: 42, height: 42, backgroundColor: c.blue, alignItems: 'center', justifyContent: 'center' },
});
