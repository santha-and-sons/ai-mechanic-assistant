// AirPods mode's spoken words: `npm test` (Node runs src/lib/speech.ts directly).
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { parseCommand, segments, speakable, stripAnswer, vehicleTerms, wake } from '../src/lib/speech.ts';

test('citations, Markdown and the followups block are not read out', () => {
  assert.equal(speakable('**Front hub nut:** 260 Nm [3][4].'), 'Front hub nut: 260 newton metres.');
  assert.equal(stripAnswer('- 260 Nm [1]\n<followups>\nWhat about the rear?\n</followups>'), '- 260 Nm [1]');
  assert.equal(stripAnswer('- 260 Nm [1]\n<follo'), '- 260 Nm [1]\n');
});

test('units, ranges, tolerances and thread sizes are spoken in full', () => {
  assert.equal(speakable('Tighten to 8-10 Nm'), 'Tighten to 8 to 10 newton metres');
  assert.equal(speakable('Standard 11.5 mm (0.453 in)'), 'Standard 11.5 millimetres (0.453 inches)');
  assert.equal(speakable('55 N·m (561 kgf·cm, 41 ft·lbf)'), '55 newton metres (561 kilogram-force centimetres, 41 foot-pounds)');
  assert.equal(speakable('Clearance 0.20 ± 0.05 mm'), 'Clearance 0.20 plus or minus 0.05 millimetres');
  assert.equal(speakable('M10 x 1.25 bolt'), 'M10 by 1.25 bolt');
  assert.equal(speakable('Coolant 90 °C, pressure 118 kPa, 12.6 V.'), 'Coolant 90 degrees Celsius, pressure 118 kilopascals, 12.6 volts.');
  assert.equal(speakable('Labour: 1.4 hrs'), 'Labour: 1.4 hours');
  assert.equal(speakable('Idle 700 rpm'), 'Idle 700 R P M');
});

test('words that only look like units after a number are left alone', () => {
  assert.equal(speakable('Do step 5 in the order shown'), 'Do step 5 in the order shown');
  assert.equal(speakable('Part 90119-10567 replaces it'), 'Part 90119-10567 replaces it');
  assert.equal(speakable('Built 08/2013 - 04/2014'), 'Built 08/2013 to 04/2014');
});

test('fault codes, figures and abbreviations', () => {
  assert.equal(speakable('Code P0301 means cylinder 1 misfire'), 'Code P 0 3 0 1 means cylinder 1 misfire');
  assert.equal(speakable('For the marks, see the figure in source [2].'), "For the marks, there's a figure for this on screen, source 2.");
  assert.equal(speakable('See the figures in sources [2][5]'), "there's a figure for this on screen, sources 2 and 5");
  assert.equal(speakable('Use SST e.g. 09950-30012 on the LH side w/ grease'), 'Use special service tool for example, 09950-30012 on the left hand side with grease');
  assert.equal(speakable('Applies to 2WD/4WD models'), 'Applies to 2WD or 4WD models');
});

test('a short answer is read in one piece', () => {
  const s = segments('- Front axle nut: 100 Nm [1]\n- Rear axle nut: 127 Nm [2]');
  assert.deepEqual(s, ['Front axle nut: 100 newton metres. Rear axle nut: 127 newton metres.']);
});

test('a procedure is read a step at a time, with the count first', () => {
  const answer = [
    'Front brake pad replacement:',
    '1. Raise the vehicle and remove the front wheel [1].',
    '2. Remove the two caliper slide pin bolts and lift the caliper off the bracket, supporting it with wire so the hose is not stretched [1].',
    '3. Remove the old pads and the anti-squeal shims, then clean the bracket slide surfaces and apply a thin coat of brake grease [2].',
    '4. Push the piston back with a C-clamp while watching the fluid level in the master cylinder reservoir [2].',
    '5. Fit the new pads and shims, refit the caliper and tighten the slide pin bolts to 34 Nm [3].',
    '6. Pump the brake pedal several times before driving [3].',
  ].join('\n');
  const s = segments(answer);
  assert.equal(s.length, 7);
  assert.equal(s[0], 'Front brake pad replacement:');
  assert.match(s[1], /^There are 6 steps\. Step 1: Raise the vehicle/);
  assert.match(s[5], /^Step 5: .*34 newton metres\.$/);
});

test('a long list of facts is read three points at a time, headings leading their group', () => {
  const answer = ['## Specs', ...Array.from({ length: 7 }, (_, i) => `- Item ${i + 1} bolt torque is ${20 + i} Nm on the left and right side brackets [1]`)].join('\n');
  const s = segments(answer);
  assert.equal(s.length, 3);
  assert.match(s[0], /^Specs\. Item 1 bolt/);
  assert.match(s[2], /^Item 7 /);
});

test('commands are only whole short phrases', () => {
  assert.deepEqual(parseCommand('Next.'), { kind: 'next' });
  assert.deepEqual(parseCommand('OK, next please'), { kind: 'next' });
  assert.deepEqual(parseCommand('Say that again'), { kind: 'repeat' });
  assert.deepEqual(parseCommand("Where's that from?"), { kind: 'sources' });
  assert.deepEqual(parseCommand("That's wrong"), { kind: 'down' });
  assert.deepEqual(parseCommand('End AirPods mode'), { kind: 'end' });
  assert.deepEqual(parseCommand('change vehicle'), { kind: 'newchat' });
  assert.equal(parseCommand('what is the next step after removing the caliper'), null);
  assert.equal(parseCommand('stop the bleeding procedure how'), null);
  assert.equal(parseCommand('two'), null);
  assert.deepEqual(parseCommand('Number two', { picking: true }), { kind: 'pick', n: 2 });
  assert.deepEqual(parseCommand('the first one', { picking: true }), { kind: 'pick', n: 1 });
});

test('the wake word, alone or leading a question', () => {
  assert.deepEqual(wake('Hey mechanic'), { woke: true, rest: '' });
  assert.deepEqual(wake("Mechanic, what's the front axle torque?"), { woke: true, rest: "what's the front axle torque?" });
  assert.deepEqual(wake('Hey Mechanics what oil does it take'), { woke: true, rest: 'what oil does it take' });
  assert.equal(wake('pass me the mechanic gloves').woke, false);
  assert.equal(wake('the torque is what').woke, false);
});

test('vehicle words for the recogniser', () => {
  const t = vehicleTerms('2015 BMW S1000RR');
  assert.ok(t.includes('BMW S1000RR') && t.includes('S1000RR') && !t.includes('2015'));
});

test('fixHeard repairs regular mishearings only', async () => {
  const { fixHeard } = await import('../src/lib/speech.ts');
  assert.equal(fixHeard('Front axle talk front pinch bolt talk'), 'Front axle torque front pinch bolt torque');
  assert.equal(fixHeard('Talk me through the timing belt'), 'Talk me through the timing belt');
  assert.equal(fixHeard("What's the talk spec"), "What's the torque spec");
  assert.equal(fixHeard('2016 F1 150 washer jet'), '2016 F-150 washer jet');
  assert.equal(fixHeard('it has dtcp068a and p 2074 stored'), 'it has DTC P068A and P2074 stored');
  assert.equal(fixHeard('C 300 brake pads'), 'C 300 brake pads');
});
