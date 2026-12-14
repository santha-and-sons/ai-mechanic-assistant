// AirPods mode's words: a written answer turned into what is read aloud (in chunks the mechanic
// steps through), and what was heard turned into a command or a question.
// No imports, so `npm test` runs it with plain Node (tests/speech.test.mjs).

export type Block = { kind: 'h' | 'p' | 'li' | 'ol'; text: string; n?: number };

/** The answer without its <followups> block (or the start of one still streaming). */
export function stripAnswer(text: string): string {
  let out = text.replace(/\s*<followups>[\s\S]*$/, '');
  const i = out.lastIndexOf('<');
  if (i >= 0 && '<followups>'.startsWith(out.slice(i))) out = out.slice(0, i);
  return out;
}

/** The answer's lines as AnswerText.tsx lays them out: headings, paragraphs, dot points, steps. */
export function blocks(text: string): Block[] {
  const out: Block[] = [];
  for (const line of stripAnswer(text).split('\n')) {
    const l = line.trim();
    let m: RegExpMatchArray | null;
    if (!l) continue;
    if ((m = l.match(/^#{1,6}\s+(.*)$/))) out.push({ kind: 'h', text: m[1] });
    else if ((m = l.match(/^[-*•]\s+(.*)$/))) out.push({ kind: 'li', text: m[1] });
    else if ((m = l.match(/^(\d+)[.)]\s+(.*)$/))) out.push({ kind: 'ol', text: m[2], n: Number(m[1]) });
    else out.push({ kind: 'p', text: l });
  }
  return out;
}

// Units after a number, longest spellings first. `end` units need punctuation or the end after
// them, as the letters are also ordinary words ("5 in the kit", "step 3 a bolt").
const NUM = String.raw`(\d+(?:[.,]\d+)?)`;
const UNITS: [string, string, boolean?][] = [
  [String.raw`N\s?[·.\-]?\s?m`, 'newton metres'],
  [String.raw`kgf\s?[·.\-]?\s?cm|kg\s?[·.\-]\s?cm`, 'kilogram-force centimetres'],
  [String.raw`kgf\s?[·.\-]?\s?m`, 'kilogram-force metres'],
  [String.raw`ft\.?\s?[·.\-]?\s?lbf?s?\.?|lbf?\s?[·.\-]\s?ft|ft\.?\s?pounds?`, 'foot-pounds'],
  [String.raw`in\.?\s?[·.\-]\s?lbf?s?\.?|lbf?\s?[·.\-]\s?in|in\.?\s?lbs?\.?`, 'inch-pounds'],
  [String.raw`°\s?C|º\s?C|deg\.?\s?C`, 'degrees Celsius'],
  [String.raw`°\s?F|º\s?F|deg\.?\s?F`, 'degrees Fahrenheit'],
  [String.raw`kPa`, 'kilopascals'], [String.raw`MPa`, 'megapascals'], [String.raw`psi`, 'P S I'],
  [String.raw`km\/h|kph`, 'kilometres per hour'], [String.raw`mph`, 'miles per hour'],
  [String.raw`rpm|r\/min`, 'R P M'],
  [String.raw`mm`, 'millimetres'], [String.raw`cm`, 'centimetres'], [String.raw`km`, 'kilometres'],
  [String.raw`kΩ|k\s?ohms?`, 'kilohms'], [String.raw`MΩ|M\s?ohms?`, 'megohms'], [String.raw`Ω|ohms?`, 'ohms'],
  [String.raw`mV`, 'millivolts'], [String.raw`mA`, 'milliamps'], [String.raw`kW`, 'kilowatts'],
  [String.raw`mL|ml`, 'millilitres'], [String.raw`cc`, 'C C'], [String.raw`qts?\.?`, 'quarts'],
  [String.raw`kg`, 'kilograms'], [String.raw`lbs?\.?`, 'pounds'], [String.raw`oz`, 'ounces'],
  [String.raw`hrs?\.?|hours?`, 'hours'], [String.raw`mins?\.?`, 'minutes'], [String.raw`secs?\.?`, 'seconds'],
  [String.raw`%`, 'percent'],
  [String.raw`V`, 'volts', true], [String.raw`A`, 'amps', true], [String.raw`W`, 'watts', true],
  [String.raw`L`, 'litres', true], [String.raw`in\.?|"`, 'inches', true], [String.raw`m`, 'metres', true],
  [String.raw`h`, 'hours', true], [String.raw`s`, 'seconds', true], [String.raw`g`, 'grams', true],
];
const UNIT_RES = UNITS.map(([pat, said, end]) => [
  new RegExp(NUM + String.raw`\s?(?:${pat})` + (end ? String.raw`(?=\s*[),.;:]|\s*$)` : String.raw`(?![A-Za-z])`), 'g'),
  said,
] as const);

const ABBREV: [RegExp, string][] = [
  [/\be\.g\.,?\s*/gi, 'for example, '], [/\bi\.e\.,?\s*/gi, 'that is, '], [/\betc\./gi, 'and so on'],
  [/\bapprox\.?\s*/gi, 'approximately '], [/\bincl\.\s*/gi, 'including '], [/\bmax\.\s*/gi, 'maximum '],
  [/\bmin\.\s+(?=[a-z])/gi, 'minimum '], [/\bw\/o\b/gi, 'without'], [/\bw\/\s*/gi, 'with '],
  [/\bvs\.?\s/gi, 'versus '], [/\bNo\.\s*(?=\d)/g, 'number '], [/\bLH\b/g, 'left hand'], [/\bRH\b/g, 'right hand'],
  [/\bA\/C\b/g, 'air conditioning'], [/\s&\s/g, ' and '], [/\bSST\b/g, 'special service tool'],
];

/** One line of an answer as it should sound: no citations or Markdown, units and codes in words. */
export function speakable(line: string): string {
  let s = line;
  // "see the figure in source [3]" / "figures in sources [3][5]": the figure is on the screen
  s = s.replace(/\bsee (?:the )?(figures?|diagrams?|illustrations?) in sources? ((?:\[\d+\](?:\s*(?:,|and)?\s*)?)+)/gi, (_m, _w, refs: string) => {
    const ns = refs.match(/\d+/g) ?? [];
    return `there's a figure for this on screen, source${ns.length > 1 ? 's' : ''} ${ns.length > 1 ? ns.slice(0, -1).join(', ') + ' and ' + ns[ns.length - 1] : ns[0]}`;
  });
  s = s.replace(/\[image:[^\]]*\]/gi, '');
  s = s.replace(/\s*\[\d+\]/g, '');           // citations
  s = s.replace(/\*\*|__|`/g, '');            // Markdown
  s = s.replace(/±\s?/g, 'plus or minus ');
  s = s.replace(/\bM(\d+)\s?[x×]\s?(\d+(?:\.\d+)?)/g, 'M$1 by $2');
  s = s.replace(/(\d)\s?[x×]\s?(\d)/g, '$1 by $2');
  // ranges: "8-10 Nm", "0.8 - 1.0 mm"; not part numbers ("90119-10567") or dates' own dashes
  s = s.replace(/(^|[^\d\-.])(\d{1,4}(?:\.\d+)?)\s?[-–—]\s?(\d{1,4}(?:\.\d+)?)(?![\d\-])/g, '$1$2 to $3');
  for (const [re, said] of UNIT_RES) s = s.replace(re, `$1 ${said}`);
  s = s.replace(/\b([PBCU])([0-9A-F]{4})\b/g, (_m, l: string, d: string) => `${l} ${d.split('').join(' ')}`); // fault codes
  for (const [re, said] of ABBREV) s = s.replace(re, said);
  // "removal/installation", "2WD/4WD"; not dates ("08/2013") or "km/h"
  s = s.replace(/\b(\w*[A-Za-z]\w*)\/(\w*[A-Za-z]\w*)\b/g, (m, a: string, b: string) => (a.length < 2 || b.length < 2 ? m : `${a} or ${b}`));
  s = s.replace(/[–—]/g, ', ');
  s = s.replace(/\s+([,.;:])/g, '$1').replace(/\(\s*\)/g, '').replace(/\s{2,}/g, ' ').trim();
  return s;
}

const words = (s: string) => (s.match(/\S+/g) ?? []).length;
const sentence = (s: string) => (s && !/[.!?:]$/.test(s) ? s + '.' : s);

/** The answer in the pieces it is read in: short answers whole; procedures a step at a time
 *  ("There are 7 steps. Step 1: ..."); long lists of facts three points at a time. */
export function segments(answer: string, { whole = 60, perGroup = 3 } = {}): string[] {
  const bs = blocks(answer).map((b) => ({ ...b, text: speakable(b.text) })).filter((b) => b.text);
  if (!bs.length) return [];
  const all = bs.map((b) => sentence(b.text)).join(' ');
  if (words(all) <= whole) return [all];

  const steps = bs.filter((b) => b.kind === 'ol').length;
  const out: string[] = [];
  let lead = '';       // headings and the like carried into the next piece
  let group: string[] = [];
  const flush = () => { if (group.length) { out.push(sentence(lead + group.join(' '))); lead = ''; group = []; } };
  let sawStep = false;
  for (const b of bs) {
    if (b.kind === 'h') { flush(); lead += sentence(b.text) + ' '; continue; }
    if (b.kind === 'ol') {
      flush();
      const intro = !sawStep && steps > 1 ? `There are ${steps} steps. ` : '';
      sawStep = true;
      out.push(sentence(lead + intro + (steps > 1 ? `Step ${b.n}: ` : '') + b.text));
      lead = '';
      continue;
    }
    if (b.kind === 'p') { flush(); out.push(sentence(lead + b.text)); lead = ''; continue; }
    group.push(sentence(b.text));
    if (group.length >= perGroup || words(group.join(' ')) > 45) flush();
  }
  flush();
  if (lead.trim()) out.push(lead.trim());
  return out;
}

// -- what was heard ------------------------------------------------------------------------------

export type Command =
  | { kind: 'next' | 'repeat' | 'back' | 'all' | 'stop' | 'sources' | 'down' | 'up' | 'newchat' | 'end' }
  | { kind: 'pick'; n: number };

/** Lower case, no punctuation, single spaces: how commands are matched. */
export function norm(text: string): string {
  return text.toLowerCase().replace(/[’']/g, '').replace(/[^a-z0-9 ]+/g, ' ').replace(/\s+/g, ' ').trim();
}

const PHRASES: [Command['kind'], string[]][] = [
  ['end', ['end airpods mode', 'stop airpods mode', 'exit airpods mode', 'turn off airpods mode', 'airpods mode off',
           'airpods off', 'goodbye', 'bye', 'good bye', 'thats all', 'im done', 'end session', 'stop listening', 'turn off', 'switch off']],
  ['newchat', ['new chat', 'change vehicle', 'different vehicle', 'another vehicle', 'different car', 'new vehicle',
               'change car', 'switch vehicle', 'change the vehicle', 'new car', 'different bike', 'change bike']],
  ['next', ['next', 'next step', 'next one', 'continue', 'go on', 'keep going', 'carry on', 'done', 'got it', 'and then',
            'whats next', 'then what', 'more', 'next please', 'ok next', 'okay next', 'go ahead']],
  ['repeat', ['repeat', 'repeat that', 'say again', 'say that again', 'again', 'what', 'pardon', 'sorry', 'come again',
              'one more time', 'repeat please', 'what was that']],
  ['back', ['back', 'go back', 'previous', 'previous step', 'last step', 'step back']],
  ['all', ['read it all', 'read all', 'read everything', 'everything', 'the rest', 'read the rest', 'all of it', 'read all of it']],
  ['stop', ['stop', 'quiet', 'be quiet', 'shut up', 'enough', 'cancel', 'pause', 'hold on', 'wait', 'stop talking', 'ok stop', 'okay stop']],
  ['sources', ['wheres that from', 'where is that from', 'source', 'sources', 'whats the source', 'which page', 'what page',
               'what source', 'where did that come from', 'which source']],
  ['down', ['thats wrong', 'wrong', 'thumbs down', 'bad answer', 'thats not right', 'incorrect', 'that is wrong', 'not right']],
  ['up', ['thats right', 'thumbs up', 'good answer', 'correct', 'perfect', 'that is right', 'great answer']],
];
const LOOKUP = new Map<string, Command['kind']>();
for (const [kind, ps] of PHRASES) for (const p of ps) LOOKUP.set(p, kind);
const PICKS: Record<string, number> = { one: 1, first: 1, '1': 1, two: 2, second: 2, '2': 2, to: 2, too: 2, three: 3, third: 3, '3': 3 };

/** A command, when the whole thing said is one (short, so a question that contains "next" stays a
 *  question). `picking`: choosing among numbered vehicles, so "two" means the second. */
export function parseCommand(text: string, { picking = false } = {}): Command | null {
  let n = norm(text).replace(/^(?:um+|uh+|ok|okay|hey|yeah|so|and)\s+/, '').replace(/\s+please$/, '');
  if (!n || n.split(' ').length > 6) return null;
  if (picking) {
    const m = n.match(/^(?:number |the |option )?(one|two|three|first|second|third|1|2|3|to|too)(?: one)?$/);
    if (m) return { kind: 'pick', n: PICKS[m[1]] };
  }
  n = n.replace(/^(?:the )/, '');
  const kind = LOOKUP.get(n);
  return kind ? ({ kind } as Command) : null;
}

/** "Hey mechanic, what's the ..." -> woke, rest "what's the ...". The recogniser hears the name a
 *  few ways ("mechanic", "mechanics", "mechanical", "a mechanic"). */
export function wake(text: string): { woke: boolean; rest: string } {
  const m = text.trim().match(/^\W*(?:(?:hey|hi|ok|okay|oi|yo|a)[\s,]+)?(?:mechanic|mechanics|mechanical|mechanic's)\b[\s,.!?:-]*(.*)$/i);
  return m ? { woke: true, rest: m[1].trim() } : { woke: false, rest: text.trim() };
}

/** Words that help the recogniser with workshop talk (Apple's contextualStrings), plus the vehicle's. */
/**
 * Fix the recogniser's regular mishearings of workshop words in a spoken question before it is
 * searched (measured on the recorded eval questions). Only fixes that cannot change a real question:
 * "talk" means torque unless it is "talk me through", fault codes are rejoined, F1 150 is the F-150.
 */
export function fixHeard(text: string): string {
  return text
    .replace(/\btalk(?!\s+(?:me|you|us|him|her|them|to|about|through|with|it)\b)\b/gi, (m) => (m[0] === 'T' ? 'Torque' : 'torque'))
    .replace(/\bF\s?1\s?([1-4]50)\b/g, 'F-$1')
    .replace(/\bdtc\s?([pbcu])\s?(\d[0-9a-f]{3})\b/gi, (_m, l: string, d: string) => `DTC ${l.toUpperCase()}${d.toUpperCase()}`)
    .replace(/\b([pbcu])\s(\d{4}|\d[0-9a-f]{3})\b/gi, (_m, l: string, d: string) => `${l.toUpperCase()}${d.toUpperCase()}`);
}

export const WORKSHOP_TERMS = [
  'mechanic', 'hey mechanic', 'torque', 'torque spec', 'newton metres', 'foot pounds', 'inch pounds', 'caliper', 'brake caliper',
  'rotor', 'brake disc', 'brake pads', 'brake fluid', 'bleed the brakes', 'master cylinder', 'ABS', 'wheel bearing', 'hub nut',
  'axle nut', 'front axle', 'CV joint', 'CV boot', 'tie rod', 'ball joint', 'control arm', 'swingarm', 'sprocket', 'chain slack',
  'drive chain', 'fork oil', 'shock absorber', 'strut', 'coil spring', 'sway bar', 'camshaft', 'crankshaft', 'timing belt',
  'timing chain', 'tensioner', 'idler pulley', 'serpentine belt', 'drive belt', 'alternator', 'starter motor', 'thermostat',
  'water pump', 'coolant', 'radiator', 'head gasket', 'cylinder head', 'valve clearance', 'spark plug', 'ignition coil',
  'fuel injector', 'fuel pump', 'throttle body', 'MAF sensor', 'O2 sensor', 'oxygen sensor', 'EGR valve', 'DPF', 'turbo',
  'intercooler', 'ECU', 'DTC', 'fault code', 'OBD', 'wiring diagram', 'fuse', 'relay', 'connector', 'ground strap', 'battery',
  'transmission fluid', 'ATF', 'gearbox', 'clutch', 'flywheel', 'differential', 'diff oil', 'transfer case', 'tail shaft',
  'drive shaft', 'engine oil', 'oil filter', 'sump plug', 'drain plug', 'labour time', 'service bulletin', 'TSB', 'removal',
  'installation', 'specification', 'firing order', 'compression test', 'TPMS', 'power steering', 'next step', 'read it all',
];

/** Contextual strings for one vehicle: its label's words and pairs ("BMW S1000RR", "S1000RR"). */
export function vehicleTerms(label: string): string[] {
  const ws = label.split(/[\s,/()]+/).filter((w) => w.length > 1 && !/^\d{4}$/.test(w));
  const pairs = ws.slice(0, -1).map((w, i) => `${w} ${ws[i + 1]}`);
  return [label, ...ws, ...pairs].slice(0, 20);
}
