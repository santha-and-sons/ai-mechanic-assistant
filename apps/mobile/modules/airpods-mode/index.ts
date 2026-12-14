// AirPods mode's native voice session (ios/AirpodsModeModule.swift). iOS only: elsewhere `native`
// is null and the mode is not offered.
import { requireOptionalNativeModule } from 'expo';

type EventSubscription = { remove(): void };

export type ListenOptions = {
  mode?: 'question' | 'wake' | 'barge' | 'vehicle';
  terms?: string[];
  silenceMs?: number;
  timeoutMs?: number;
  onDevice?: boolean;
};

export type StartInfo = { voice: string; quality: number; input: string; output: string; onDevice: boolean };

type Events = {
  onPartial: (e: { text: string; mode: string }) => void;
  onUtterance: (e: { text: string; mode: string; timedOut: boolean }) => void;
  onSpoken: (e: { id: string; interrupted: boolean }) => void;
  onRemote: (e: { command: 'toggle' | 'next' | 'back' }) => void;
  onInterrupt: (e: { state: 'began' | 'ended' }) => void;
  onRoute: (e: { change: 'lost' | 'new'; output: string }) => void;
  onError: (e: { message: string }) => void;
  onLog: (e: { message: string }) => void;
};

type Native = {
  requestPermissions(): Promise<{ speech: boolean; mic: boolean }>;
  start(): Promise<StartInfo>;
  stop(): void;
  isRunning(): boolean;
  listen(opts: ListenOptions): void;
  stopListening(): void;
  speak(text: string, id: string): void;
  stopSpeaking(): void;
  tone(kind: 'listen' | 'heard' | 'end' | 'tick'): void;
  setNowPlaying(title: string, subtitle: string): void;
  transcribeFile(path: string, terms: string[]): Promise<string>;
  documentsPath(): string;
  readFile(path: string): Promise<string>;
  writeFile(path: string, text: string): Promise<void>;
  addListener<K extends keyof Events>(event: K, listener: Events[K]): EventSubscription;
};

export const native = requireOptionalNativeModule<Native>('AirpodsMode');
export type { Events };
