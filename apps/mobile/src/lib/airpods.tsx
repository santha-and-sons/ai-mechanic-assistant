// AirPods mode: a hands-free conversation with the app, carried on with the phone locked.
//
// What is heard goes into the chat exactly like a typed question (Chat registers its own send),
// so the answer, its sources and the saved chat are the same as typing; the answer is then read
// out in pieces (lib/speech.ts). The native module (modules/airpods-mode) owns the microphone and
// speaker for the whole session, which is what keeps iOS running the app in the background.
//
// The conversation:
//   no vehicle yet -> "Which vehicle are you working on?" -> searched, confirmed (or "one, two, three")
//   question -> tone, "thinking" -> answer read a piece at a time ("next", "repeat", "back" between)
//   after the last piece, ~10 s to just ask a follow-up; then it waits for "mechanic ..." so
//   workshop chatter is not taken as questions. An AirPods press means "I want to ask" (or "stop").
import { createContext, ReactNode, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { Platform } from 'react-native';

import { native, type ListenOptions } from '../../modules/airpods-mode';
import { api, q } from './api';
import { Command, fixHeard, parseCommand, segments, vehicleTerms, wake, WORKSHOP_TERMS } from './speech';
import { Chosen, useApp } from './state';
import type { Vehicle } from './types';

export type Phase = 'off' | 'starting' | 'listening' | 'thinking' | 'speaking' | 'waiting' | 'paused';

/** What Chat hands back for a question: the answer as written, or the question it asks back. */
export type VoiceAnswer = { text: string; error?: string; ask?: { question: string; options: string[] } | null; sources: string[] };
export type ChatHandle = { ask: (question: string) => Promise<VoiceAnswer>; vote: (v: 'up' | 'down') => boolean };

type Ui = { phase: Phase; heard: string; step: { i: number; n: number } | null; note: string };
type Expect = 'none' | 'vehicle' | 'pick' | 'question' | 'waiting';
type AppBits = { vehicle: Chosen | null; ready: boolean; choose: (v: Chosen) => void; newChat: () => void };

const IDLE_MS = 20 * 60 * 1000;          // no questions for this long: the mode turns itself off
const FOLLOW_UP_MS = 10_000;             // after an answer, just ask (no "mechanic" needed)
const PROMPT_MS = 9_000;                 // after the tone, say your question
const SLOW_MS = 4_500;                   // the manual search taking this long: "Still checking"
const STEP_KINDS = new Set(['next', 'repeat', 'back', 'all', 'sources']);
const BARGE_TERMS = ['stop', 'next', 'repeat', 'back', 'mechanic', 'hey mechanic', 'read it all', 'end AirPods mode'];
const WAKE_TERMS = ['mechanic', 'hey mechanic', 'next', 'repeat', 'back', 'read it all', "where's that from"];

class Controller {
  on = false;
  chat: ChatHandle | null = null;
  private subs: { remove(): void }[] = [];
  private expect: Expect = 'none';
  private picks: Vehicle[] = [];
  private answer: { chunks: string[]; i: number; sources: string[]; steps: boolean } | null = null;
  private speaking: { id: string; resolve: (finished: boolean) => void } | null = null;
  private seq = 0;
  private thinking = false;
  private tries = 0;
  private pausedFor: 'route' | 'call' | null = null;
  private idle?: ReturnType<typeof setTimeout>;

  constructor(private ui: (p: Partial<Ui>) => void, private app: () => AppBits) {}

  // -- on / off ---------------------------------------------------------------------------------

  async start() {
    if (!native || this.on) return;
    this.ui({ phase: 'starting', note: '', heard: '', step: null });
    const p = await native.requestPermissions().catch(() => ({ mic: false, speech: false }));
    if (!p.mic || !p.speech) {
      this.ui({ phase: 'off', note: 'Allow the microphone and speech recognition for Mechanic Assistant in Settings to use AirPods mode.' });
      return;
    }
    try {
      const info = await native.start();
      if (__DEV__) console.log('[airpods] started', info);
    } catch (e) {
      this.ui({ phase: 'off', note: `AirPods mode could not start: ${(e as Error).message}` });
      return;
    }
    this.on = true;
    this.subs = [
      native.addListener('onUtterance', (e) => this.onUtterance(e.text, e.mode, e.timedOut)),
      native.addListener('onPartial', (e) => { if (e.mode === 'question' || e.mode === 'vehicle') this.ui({ heard: e.text }); }),
      native.addListener('onSpoken', (e) => this.onSpoken(e.id)),
      native.addListener('onRemote', (e) => this.onRemote(e.command)),
      native.addListener('onInterrupt', (e) => this.onInterrupt(e.state)),
      native.addListener('onRoute', (e) => this.onRoute(e.change)),
      native.addListener('onError', (e) => { if (__DEV__) console.log('[airpods] error', e.message); this.ui({ note: e.message }); }),
      native.addListener('onLog', (e) => { if (__DEV__) console.log('[airpods]', e.message); }),
    ];
    this.resetIdle();
    const { vehicle, ready } = this.app();
    if (ready && vehicle && this.chat) {
      if (await this.say(`AirPods mode is on. Ask me about the ${vehicle.label}.`)) this.followUp(15_000);
    } else {
      this.askVehicle();
    }
  }

  async stop(sayBye = false) {
    if (!this.on || !native) return;
    if (sayBye) await this.say('AirPods mode is off.', false);
    this.on = false;
    this.hush();
    clearTimeout(this.idle);
    this.subs.forEach((s) => s.remove());
    this.subs = [];
    native.stop();
    this.expect = 'none';
    this.answer = null;
    this.thinking = false;
    this.pausedFor = null;
    this.ui({ phase: 'off', heard: '', step: null });
  }

  private resetIdle() {
    clearTimeout(this.idle);
    this.idle = setTimeout(() => {
      if (this.on) this.say('No questions for a while, so AirPods mode is turning off.', false).then(() => this.stop());
    }, IDLE_MS);
  }

  // -- speaking and listening -------------------------------------------------------------------

  private opts(mode: 'question' | 'vehicle' | 'wake' | 'barge', timeoutMs = 0): ListenOptions {
    const v = this.app().vehicle;
    const terms = [...(v ? vehicleTerms(v.label) : []), ...WORKSHOP_TERMS].slice(0, 100);
    if (mode === 'wake') return { mode, terms: [...WAKE_TERMS, ...terms].slice(0, 100), silenceMs: 900, onDevice: true };
    if (mode === 'barge') return { mode, terms: BARGE_TERMS, silenceMs: 600, onDevice: true };
    return { mode, terms, silenceMs: mode === 'vehicle' ? 1400 : 1200, timeoutMs };
  }

  /** Speak; true when it was heard to the end. While speaking, "stop", "next", "mechanic ..." cut in. */
  private say(text: string, barge = true): Promise<boolean> {
    if (!this.on || !native) return Promise.resolve(false);
    this.hush();
    const id = String(++this.seq);
    this.expect = 'none';
    this.ui({ phase: 'speaking' });
    return new Promise((resolve) => {
      this.speaking = { id, resolve };
      native!.speak(text, id);
      if (barge) native!.listen(this.opts('barge'));
      else native!.stopListening();
    });
  }

  /** Stop speaking now (the interrupted say() resolves false). */
  private hush() {
    const s = this.speaking;
    if (!s) return;
    this.speaking = null;
    native?.stopSpeaking();
    s.resolve(false);
  }

  private onSpoken(id: string) {
    if (this.speaking?.id !== id) return;
    const r = this.speaking.resolve;
    this.speaking = null;
    r(true);
  }

  private listenFor(expect: Exclude<Expect, 'none'>, timeoutMs = 0) {
    if (!this.on || !native) return;
    this.expect = expect;
    if (expect === 'waiting') {
      this.ui({ phase: 'waiting', heard: '' });
      native.setNowPlaying('AirPods mode', 'Say "mechanic" to ask');
      native.listen(this.opts('wake'));
    } else {
      this.ui({ phase: 'listening', heard: '' });
      native.setNowPlaying('AirPods mode', 'Listening');
      native.listen(this.opts(expect === 'question' ? 'question' : 'vehicle', timeoutMs));
    }
  }

  /** After an answer: just ask, for a few seconds. */
  private followUp(ms = FOLLOW_UP_MS) {
    native?.tone('listen');
    this.listenFor('question', ms);
  }

  /** The tone, then the question (after "mechanic" alone, or an AirPods press). */
  private promptQuestion() {
    native?.tone('listen');
    this.listenFor('question', PROMPT_MS);
  }

  private wait() { this.listenFor('waiting'); }

  // -- what was heard ---------------------------------------------------------------------------

  private onUtterance(text: string, mode: string, timedOut: boolean) {
    if (!this.on) return;
    if (mode === 'barge') { this.onBarge(text); return; }
    if (this.speaking || this.thinking) return;
    const want = this.expect === 'waiting' ? 'wake' : this.expect === 'question' ? 'question' : this.expect === 'none' ? '' : 'vehicle';
    if (mode !== want) return;   // from a turn that has since been replaced
    if (__DEV__) console.log('[airpods] heard', JSON.stringify(text), mode, timedOut ? '(timed out)' : '');
    if (this.expect === 'vehicle') this.onVehicle(text, timedOut);
    else if (this.expect === 'pick') this.onPick(text, timedOut);
    else if (this.expect === 'question') this.onQuestion(text, timedOut);
    else if (this.expect === 'waiting') this.onWaiting(text);
  }

  private onBarge(text: string) {
    if (!this.speaking) return;
    const cmd = parseCommand(text);
    const w = wake(text);
    if (cmd && cmd.kind !== 'up' && cmd.kind !== 'down' && cmd.kind !== 'pick') {
      this.hush();
      this.command(cmd);
    } else if (w.woke) {
      this.hush();
      if (w.rest) this.question(w.rest); else this.promptQuestion();
    } else {
      native?.listen(this.opts('barge'));  // not for us (or our own voice): keep listening over it
    }
  }

  private onQuestion(text: string, timedOut: boolean) {
    if (timedOut || !text) { this.wait(); return; }
    const w = wake(text);
    const body = w.woke ? w.rest : text;
    if (!body) { this.promptQuestion(); return; }
    this.question(body);
  }

  private onWaiting(text: string) {
    const w = wake(text);
    if (w.woke) {
      if (!this.chat) { this.askVehicle(); return; }
      if (!w.rest) { this.promptQuestion(); return; }
      this.question(w.rest);
      return;
    }
    const cmd = parseCommand(text);
    if (cmd && this.answer && STEP_KINDS.has(cmd.kind)) { this.command(cmd); return; }
    this.wait();   // workshop talk: not for us
  }

  /** A command, or a question for the manual. */
  private question(text: string) {
    const cmd = parseCommand(text);
    if (cmd) this.command(cmd);
    else this.ask(text);
  }

  // -- the vehicle ------------------------------------------------------------------------------

  private async askVehicle(prompt = 'Which vehicle are you working on?') {
    this.answer = null;
    this.ui({ step: null });
    if (await this.say(prompt)) this.listenFor('vehicle', 15_000);
  }

  private async onVehicle(text: string, timedOut: boolean) {
    if (timedOut || !text) {
      if (this.tries++ < 1) this.askVehicle('Which vehicle? Say the year, make and model.');
      else this.wait();
      return;
    }
    const cmd = parseCommand(text);
    if (cmd?.kind === 'end') { this.stop(true); return; }
    const said = wake(text).rest || text;
    this.thinking = true;
    this.ui({ phase: 'thinking', heard: said });
    let found: Vehicle[] = [];
    try {
      found = (await api<{ vehicles: Vehicle[] }>('/api/vehicles' + q({ q: said, limit: 3 }))).vehicles;
    } catch (e) {
      this.thinking = false;
      if (await this.say(`I couldn't search the vehicles. ${(e as Error).message}`)) this.listenFor('vehicle', 15_000);
      return;
    }
    this.thinking = false;
    if (!this.on) return;
    if (!found.length) {
      if (await this.say(`I couldn't find ${said} in the app. Try the year, make and model, or add it on the screen.`)) this.listenFor('vehicle', 15_000);
      return;
    }
    if (found.length === 1) { this.useVehicle(found[0]); return; }
    this.picks = found;
    const list = found.map((v, i) => `${['One', 'Two', 'Three'][i]}: ${v.label}.`).join(' ');
    if (await this.say(`I found ${found.length}. ${list} Which one?`)) this.listenFor('pick', 15_000);
  }

  private onPick(text: string, timedOut: boolean) {
    if (timedOut || !text) { this.wait(); return; }
    const cmd = parseCommand(text, { picking: true });
    if (cmd?.kind === 'pick' && this.picks[cmd.n - 1]) { this.useVehicle(this.picks[cmd.n - 1]); return; }
    if (cmd?.kind === 'end') { this.stop(true); return; }
    this.onVehicle(text, false);   // a vehicle named instead of a number
  }

  private async useVehicle(v: Vehicle) {
    this.tries = 0;
    this.app().choose({ vehicle_id: v.vehicle_id, label: v.label });
    for (let i = 0; i < 30 && !this.chat; i++) await new Promise((r) => setTimeout(r, 100));  // the chat opening
    if (await this.say(`Got it, ${v.label}. What do you need?`)) this.followUp(15_000);
  }

  // -- questions and answers --------------------------------------------------------------------

  private async ask(question: string) {
    const chat = this.chat;
    if (!chat) { this.askVehicle(); return; }
    this.resetIdle();
    this.expect = 'none';
    this.thinking = true;
    native?.stopListening();
    native?.tone('heard');
    native?.setNowPlaying('AirPods mode', 'Checking the manual');
    this.ui({ phase: 'thinking', heard: question, step: null });
    const slow = setTimeout(() => {
      if (this.thinking && this.on) this.say('Still checking the manual.', false).then(() => { if (this.thinking) this.ui({ phase: 'thinking' }); });
    }, SLOW_MS);
    let res: VoiceAnswer;
    try { res = await chat.ask(fixHeard(question)); }
    catch (e) { res = { text: '', error: (e as Error).message, sources: [] }; }
    finally { clearTimeout(slow); }
    this.thinking = false;
    if (!this.on) return;
    this.hush();   // "Still checking" may still be playing
    if (res.error) {
      if (await this.say(`Sorry, that didn't work. ${res.error}`)) this.followUp();
      return;
    }
    if (res.ask) {   // the answer depends on something it asks back
      const opts = res.ask.options.length ? ` You can say ${res.ask.options.slice(0, -1).join(', ')}${res.ask.options.length > 1 ? ' or ' : ''}${res.ask.options[res.ask.options.length - 1]}.` : '';
      this.answer = null;
      if (await this.say(res.ask.question + opts)) this.followUp(15_000);
      return;
    }
    const chunks = segments(res.text);
    if (!chunks.length) { if (await this.say("I didn't get an answer for that.")) this.followUp(); return; }
    this.answer = { chunks, i: 0, sources: res.sources, steps: /^There are \d+ steps|^Step 1:/m.test(chunks.join('\n')) };
    this.play(0);
  }

  private async play(i: number) {
    const a = this.answer;
    if (!a) return;
    a.i = Math.max(0, Math.min(i, a.chunks.length - 1));
    const n = a.chunks.length;
    const last = a.i === n - 1;
    this.ui({ step: n > 1 ? { i: a.i + 1, n } : null });
    let text = a.chunks[a.i];
    if (a.i === 0 && !last) text += a.steps ? " Say next when you're ready." : ' Say next for more.';
    native?.setNowPlaying('AirPods mode', n > 1 ? `Part ${a.i + 1} of ${n}` : 'Answering');
    if (!(await this.say(text))) return;
    if (last) this.followUp(); else this.wait();
  }

  private async command(c: Command) {
    const a = this.answer;
    switch (c.kind) {
      case 'next':
        if (a && a.i < a.chunks.length - 1) this.play(a.i + 1);
        else if (await this.say(a ? "That's the end of that answer." : 'Ask me a question first.')) this.followUp();
        return;
      case 'back':
        if (a) this.play(a.i - 1); else this.followUp();
        return;
      case 'repeat':
        if (a) this.play(a.i);
        else if (await this.say('Nothing to repeat yet. What do you need?')) this.followUp();
        return;
      case 'all':
        if (!a) { this.followUp(); return; }
        this.ui({ step: null });
        if (await this.say(a.chunks.slice(a.i).join(' '))) { a.i = a.chunks.length - 1; this.followUp(); }
        return;
      case 'stop':
        this.wait();
        return;
      case 'sources': {
        const said = a?.sources.length ? `That's from ${a.sources.slice(0, 3).join('; and ')}.` : 'There are no sources for that one.';
        if (await this.say(said)) this.followUp();
        return;
      }
      case 'up':
      case 'down': {
        const ok = this.chat?.vote(c.kind) ?? false;
        const said = !ok ? 'There is no answer to mark yet.'
          : c.kind === 'down' ? 'Marked that answer as wrong. You can add a note on the screen later.' : 'Thanks, marked that answer as right.';
        if (await this.say(said)) this.followUp();
        return;
      }
      case 'newchat':
        this.app().newChat();
        this.chat = null;
        this.askVehicle();
        return;
      case 'end':
        this.stop(true);
        return;
      default:
        this.followUp();
    }
  }

  // -- AirPods presses, calls, AirPods out ------------------------------------------------------

  private onRemote(cmd: 'toggle' | 'next' | 'back') {
    if (!this.on) return;
    if (cmd === 'next' || cmd === 'back') { this.hush(); this.command({ kind: cmd }); return; }
    if (this.pausedFor) { this.resume(); return; }
    if (this.speaking) { this.hush(); this.wait(); return; }
    if (this.thinking) return;
    if (this.expect === 'question' || this.expect === 'vehicle' || this.expect === 'pick') { this.wait(); return; }
    if (!this.chat) this.askVehicle(); else this.promptQuestion();
  }

  private onInterrupt(state: 'began' | 'ended') {
    if (!this.on) return;
    if (state === 'began') { this.pause('call'); return; }
    if (this.pausedFor === 'call') this.resume();
  }

  private onRoute(change: 'lost' | 'new') {
    if (!this.on) return;
    if (change === 'lost') this.pause('route');
    else if (this.pausedFor === 'route') this.resume();
  }

  private pause(why: 'route' | 'call') {
    this.pausedFor = why;
    this.hush();
    native?.stopListening();
    this.expect = 'none';
    native?.setNowPlaying('AirPods mode', 'Paused');
    this.ui({ phase: 'paused', note: why === 'route' ? 'AirPods disconnected. AirPods mode is paused.' : 'Paused for a call.' });
  }

  resume() {
    if (!this.on || !this.pausedFor) return;
    this.pausedFor = null;
    this.ui({ note: '' });
    native?.tone('listen');
    this.wait();
  }

  // -- the screen's buttons ---------------------------------------------------------------------

  tap(kind: 'next' | 'repeat' | 'back' | 'talk') {
    if (!this.on) return;
    if (kind === 'talk') { this.hush(); if (!this.chat) this.askVehicle(); else this.promptQuestion(); return; }
    this.hush();
    this.command({ kind });
  }

  hasAnswer() { return !!this.answer && this.answer.chunks.length > 1; }

  /** Development only (mechanic://airpods-say?text=...): act as if `text` was just heard. */
  devHear(text: string) {
    if (!__DEV__ || !this.on) return;
    console.log('[airpods] dev heard', JSON.stringify(text), this.speaking ? 'while speaking' : this.expect);
    if (this.speaking) { this.onBarge(text); return; }
    const mode = this.expect === 'waiting' ? 'wake' : this.expect === 'question' ? 'question' : 'vehicle';
    native?.stopListening();
    this.onUtterance(text, mode, false);
  }
}

type Ctx = Ui & {
  available: boolean;
  start: () => void;
  stop: () => void;
  tap: (kind: 'next' | 'repeat' | 'back' | 'talk') => void;
  resume: () => void;
  canStep: boolean;
  registerChat: (h: ChatHandle | null) => void;
  devHear: (text: string) => void;
};

const AirpodsCtx = createContext<Ctx | null>(null);

export function AirpodsProvider({ children }: { children: ReactNode }) {
  const app = useApp();
  const appRef = useRef<AppBits>(app);
  appRef.current = app;
  const [ui, setUi] = useState<Ui>({ phase: 'off', heard: '', step: null, note: '' });
  const ctl = useRef<Controller | null>(null);
  if (!ctl.current) ctl.current = new Controller((p) => setUi((u) => ({ ...u, ...p })), () => appRef.current);

  useEffect(() => () => { ctl.current?.stop(); }, []);

  const registerChat = useCallback((h: ChatHandle | null) => { if (ctl.current) ctl.current.chat = h; }, []);
  const value: Ctx = {
    ...ui,
    available: Platform.OS === 'ios' && !!native,
    start: () => { ctl.current?.start(); },
    stop: () => { ctl.current?.stop(true); },
    tap: (k) => ctl.current?.tap(k),
    resume: () => ctl.current?.resume(),
    canStep: ctl.current.hasAnswer(),
    registerChat,
    devHear: (t) => ctl.current?.devHear(t),
  };
  return <AirpodsCtx.Provider value={value}>{children}</AirpodsCtx.Provider>;
}

export function useAirpods(): Ctx {
  const c = useContext(AirpodsCtx);
  if (!c) throw new Error('useAirpods outside AirpodsProvider');
  return c;
}
