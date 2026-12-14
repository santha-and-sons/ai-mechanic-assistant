// Developer check (mechanic://voice-check, development builds only): AirPods mode's recogniser,
// with the same workshop and vehicle words, on recorded eval questions copied into
// Documents/voicecheck (manifest.json + WAVs). Writes results.json there for the
// voice-vs-typed search comparison (rag: python -m mechanic_rag.evaluate).
import { useEffect, useState } from 'react';
import { ScrollView, Text } from 'react-native';

import { native } from '../../modules/airpods-mode';
import { vehicleTerms, WORKSHOP_TERMS } from '@/lib/speech';

type Item = { key: string; file: string; question: string; label: string };

export default function VoiceCheck() {
  const [status, setStatus] = useState('Starting…');
  useEffect(() => {
    if (!__DEV__ || !native) { setStatus('Development builds only.'); return; }
    const n = native;
    (async () => {
      const dir = n.documentsPath() + '/voicecheck';
      const items = JSON.parse(await n.readFile(dir + '/manifest.json')) as Item[];
      const out: (Item & { heard: string; error: string })[] = [];
      for (const [i, it] of items.entries()) {
        let heard = '';
        let error = '';
        for (let attempt = 0; attempt < 3 && !heard; attempt++) {
          try { heard = await n.transcribeFile(`${dir}/${it.file}`, [...vehicleTerms(it.label), ...WORKSHOP_TERMS].slice(0, 100)); error = ''; }
          catch (e) { error = (e as Error).message; await new Promise((r) => setTimeout(r, 2000 * (attempt + 1))); }
        }
        out.push({ ...it, heard, error });
        setStatus(`${i + 1} of ${items.length}${error ? ` (last error: ${error})` : ''}`);
        if (i % 10 === 9) await n.writeFile(`${dir}/results.json`, JSON.stringify(out, null, 1));
      }
      await n.writeFile(`${dir}/results.json`, JSON.stringify(out, null, 1));
      setStatus(`Done: ${out.length} transcribed, ${out.filter((o) => o.error).length} failed.`);
      console.log('[voice-check] done', out.length);
    })().catch((e) => setStatus(`Failed: ${(e as Error).message}`));
  }, []);
  return <ScrollView contentContainerStyle={{ padding: 24 }}><Text>Voice check: {status}</Text></ScrollView>;
}
