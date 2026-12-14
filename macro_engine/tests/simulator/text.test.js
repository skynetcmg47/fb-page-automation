import test from 'node:test';
import assert from 'node:assert/strict';
import { KEYBOARD_ID, compileTextCapture, keyboardCommand, playbackSteps, requireKeyboard, resolveTextValues } from '../../simulator/text.js';
import { validateRecording } from '../../simulator/events.js';
import { replayTouches } from '../../simulator/player.js';
import { context, recording } from './helpers.js';

const reply = result => `Result: Bundle[{result=${Buffer.from(JSON.stringify({ ok: true, protocol: 1, ...result })).toString('base64')}}]`;
const textRecording = () => ({ ...recording(), version: 2, textSteps: [{ type: 'text', name: 'text1', text: 'Original name', startMs: 200, durationMs: 300 }] });
const gesture = startMs => ({ startMs, durationMs: 100, points: [{ atMs: 0, x: 10, y: 40 }, { atMs: 100, x: 10, y: 40 }] });

function fakeKeyboard() {
  const calls = [];
  return {
    calls,
    async context() { return context; },
    async display() { return context; },
    async input(args) { calls.push(['touch', ...args]); },
    async shell(args) {
      calls.push(args);
      if (args[0] === 'settings') return KEYBOARD_ID;
      if (args[0] === 'input') return 'tap swipe motionevent';
      if (args[0] === 'content') return reply({});
      throw new Error(`Unexpected command ${args}`);
    },
  };
}

test('captured letters and deletion become actual text; keyboard coordinate taps are removed', () => {
  const captured = compileTextCapture([0, 200, 400, 600, 900].map(gesture), 1000, { events: [
    { kind: 'focus', atMs: 1050, session: 1 },
    { kind: 'keyboardTouch', atMs: 1300, startMs: 1200, endMs: 1300 },
    { kind: 'edit', atMs: 1301, session: 1, text: 'H' },
    { kind: 'keyboardTouch', atMs: 1500, startMs: 1400, endMs: 1500 },
    { kind: 'edit', atMs: 1501, session: 1, text: 'x' },
    { kind: 'keyboardTouch', atMs: 1700, startMs: 1600, endMs: 1700 },
    { kind: 'delete', atMs: 1701, session: 1 },
  ] });
  assert.equal(captured.keyboardGesturesSkipped, 3);
  assert.deepEqual(captured.gestures.map(item => item.startMs), [0, 900]);
  assert.deepEqual(captured.textSteps, [{ type: 'text', name: 'text1', text: 'H', startMs: 301, durationMs: 400 }]);
  validateRecording({ ...recording(), ...captured, version: 2 });
});

test('navigation splits text bursts into different replacement variables', () => {
  const captured = compileTextCapture([gesture(0), gesture(500)], 1000, { events: [
    { kind: 'edit', atMs: 1200, session: 1, text: 'Page name' },
    { kind: 'edit', atMs: 1700, session: 2, text: 'Artist' },
    { kind: 'action', atMs: 1800, session: 2, text: '5' },
    { kind: 'hide', atMs: 1900, session: 2 },
  ] });
  assert.deepEqual(captured.textSteps.map(item => item.name ?? item.type), ['text1', 'text2', 'action', 'hide']);
});

test('text and editor action sharing a millisecond retain capture order', () => {
  const data = textRecording();
  data.textSteps = [
    { type: 'text', name: 'text1', text: 'Search', startMs: 200, durationMs: 0 },
    { type: 'action', action: 3, startMs: 200, durationMs: 0 },
    { type: 'hide', startMs: 200, durationMs: 0 },
  ];
  validateRecording(data);
  assert.deepEqual(playbackSteps(data).map(step => step.type), ['gesture', 'text', 'action', 'hide']);
});

test('text replay sends recorded editor actions and keyboard hide, not keyboard taps', async () => {
  const data = textRecording();
  data.textSteps.push({ type: 'action', action: 5, startMs: 600, durationMs: 0 }, { type: 'hide', startMs: 700, durationMs: 0 });
  const adb = fakeKeyboard();
  await replayTouches(adb, data, { sleep: async () => {}, log: () => {} });
  assert.deepEqual(adb.calls.filter(args => args[0] === 'content').map(args => args[5]), ['status', 'status', 'type', 'status', 'action', 'status', 'hide']);
  assert.equal(adb.calls.filter(args => args[0] === 'touch').length, 1);
});

test('bad clock matching, missing keyboard gestures and edits to old text fail closed', () => {
  assert.throws(() => compileTextCapture([gesture(0)], 1000, { events: [
    { kind: 'keyboardTouch', startMs: 5000, endMs: 5100 },
  ] }), /Cannot match/);
  assert.throws(() => compileTextCapture([gesture(0)], 1000, { events: [{ kind: 'delete', atMs: 1200 }] }), /pre-existing/);
  assert.throws(() => compileTextCapture([gesture(0)], 1000, { events: [{ kind: 'edit', atMs: 10, text: 'bad' }] }), /timestamps/);
  assert.throws(() => compileTextCapture([], null, { events: [] }), /No physical touches/);
});

test('version 2 validates names, Unicode, action IDs, overlaps and text-only captures', () => {
  validateRecording(textRecording());
  validateRecording({ ...textRecording(), gestures: [] });
  const data = textRecording();
  for (const change of [
    { name: '' }, { name: {} }, { text: 123 }, { text: '\0' }, { text: '\ud800' },
    { startMs: 50 }, { durationMs: -1 }, { type: 'unknown' }, { type: 'action', action: 9 },
  ]) {
    assert.throws(() => validateRecording({ ...data, textSteps: [{ ...data.textSteps[0], ...change }] }));
  }
  assert.throws(() => validateRecording({ ...data, textSteps: [...data.textSteps, { ...data.textSteps[0], startMs: 900 }] }), /duplicate/);
  assert.throws(() => validateRecording({ ...data, version: 1 }), /version 2/);
  assert.deepEqual(playbackSteps(data).map(step => step.type), ['gesture', 'text']);
});

test('replacement data uses defaults and rejects typos and bad values before any ADB access', async () => {
  assert.equal(resolveTextValues(textRecording()).get('text1'), 'Original name');
  assert.equal(resolveTextValues(textRecording(), { text1: '' }).get('text1'), '');
  for (const data of [{ typo: 'oops' }, { text1: 42 }, { text1: 'x'.repeat(16385) }, null, []]) {
    const adb = fakeKeyboard();
    await assert.rejects(replayTouches(adb, textRecording(), { data }));
    assert.deepEqual(adb.calls, []);
  }
});

test('Unicode, spaces, quotes, literal %s and shell characters travel losslessly as base64', async () => {
  const text = "Ti\u1ebfng Vi\u1ec7t \ud83d\ude80 ' \" %s ; $(echo no)\nline2";
  const adb = fakeKeyboard();
  const waits = [];
  await replayTouches(adb, textRecording(), { data: { text1: text }, sleep: async duration => waits.push(duration), log: () => {} });
  const insertions = adb.calls.filter(args => args[0] === 'content' && args[5] === 'type');
  assert.equal(insertions.length, 1);
  assert.equal(Buffer.from(insertions[0][7].slice('payload:s:'.length), 'base64').toString('utf8'), text);
  assert.equal(adb.calls.filter(args => args[0] === 'touch').length, 1);
  assert.deepEqual(waits, [0, 100, 100, 300]);
});

test('wrong keyboard fails before any phone touch; bridge failure stops without retry', async () => {
  const adb = fakeKeyboard();
  const original = adb.shell;
  adb.shell = async args => args[0] === 'settings' ? 'other/.Keyboard' : original(args);
  await assert.rejects(replayTouches(adb, textRecording()), /Recorder keyboard is not selected/);
  assert.equal(adb.calls.filter(args => args[0] === 'touch').length, 0);
  adb.shell = async args => args[0] === 'content' && args[5] === 'type' ? reply({ ok: false, error: 'No focused field' }) : original(args);
  await assert.rejects(replayTouches(adb, textRecording(), { sleep: async () => {}, log: () => {} }), /No focused field/);
  assert.equal(adb.calls.filter(args => args[0] === 'touch').length, 1);
});

test('bridge rejects missing, failed and incompatible helper responses', async () => {
  await assert.rejects(keyboardCommand({ shell: async () => 'No result found.' }, 'status'), /unavailable/);
  await assert.rejects(keyboardCommand({ shell: async () => reply({ ok: false, error: 'Password blocked' }) }, 'start'), /Password blocked/);
  await assert.rejects(keyboardCommand({ shell: async () => reply({ protocol: 2 }) }, 'status'), /rejected/);
  await requireKeyboard(fakeKeyboard());
});

test('long Unicode replacements use bounded Windows-safe payloads without breaking characters', async () => {
  const text = '\u4e2d\ud83d\ude80'.repeat(5000);
  const adb = fakeKeyboard();
  await replayTouches(adb, textRecording(), { data: { text1: text }, sleep: async () => {}, log: () => {} });
  const chunks = adb.calls.filter(args => args[0] === 'content' && args[5] === 'type').map(args => Buffer.from(args[7].slice('payload:s:'.length), 'base64'));
  assert.ok(chunks.length > 1);
  assert.ok(chunks.every(chunk => chunk.length <= 4096));
  assert.ok(chunks.every(chunk => !chunk.toString('utf8').includes('\ufffd')));
  assert.equal(chunks.map(chunk => chunk.toString('utf8')).join(''), text);
});

