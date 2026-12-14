import test from 'node:test';
import assert from 'node:assert/strict';
import { TouchDecoder, classify, parseEvent, toScreen, validateRecording } from '../../simulator/events.js';
import { context, event, recording, touchEvents } from './helpers.js';

test('parses getevent numeric stream with optional device prefix', () => {
  assert.deepEqual(parseEvent('[ 123.456000] 0003 0039 ffffffff'), { timeMs: 123456, type: 3, code: 0x39, value: 0xffffffff });
  assert.equal(parseEvent('[ 1.000000] /dev/input/event0: 0000 0000 00000000').timeMs, 1000);
  assert.equal(parseEvent('permission denied'), null);
});

test('initial slot snapshot handles suppressed coordinates and preserves selected slot', () => {
  const decoder = new TouchDecoder(context);
  decoder.initialize({ version: 1, slot: 1, slots: [{ x: 0, y: 0 }, { x: 100, y: 200 }] });
  for (const item of touchEvents().filter(item => ![0x35, 0x36].includes(item.code))) decoder.feed(item);
  assert.deepEqual(decoder.gestures, recording().gestures);
  assert.throws(() => decoder.initialize({ version: 1, slot: 0, slots: [{ x: 100, y: 200 }] }), /initial touch state/);
});

test('initial slot snapshot rejects malformed or out-of-range values', () => {
  for (const state of [null, {}, { version: 1, slot: 1, slots: [{ x: 0, y: 0 }] },
    { version: 1, slot: 0, slots: [{ x: null, y: 0 }] }, { version: 1, slot: 0, slots: [{ x: 1001, y: 0 }] }]) {
    assert.throws(() => new TouchDecoder(context).initialize(state));
  }
});

test('maps raw coordinate ranges and all four display rotations', () => {
  assert.deepEqual(toScreen(100, 200, context), { x: 10, y: 40 });
  assert.deepEqual(toScreen(100, 200, { ...context, width: 201, height: 101, rotation: 1 }), { x: 40, y: 90 });
  assert.deepEqual(toScreen(100, 200, { ...context, rotation: 2 }), { x: 90, y: 160 });
  assert.deepEqual(toScreen(100, 200, { ...context, width: 201, height: 101, rotation: 3 }), { x: 160, y: 10 });
  assert.deepEqual(toScreen(1000, 1000, context), { x: 100, y: 200 });
  assert.throws(() => toScreen(1001, 200, context), /outside/);
  const offset = { ...context, touch: { ...context.touch, x: { min: 100, max: 1100 } } };
  assert.deepEqual(toScreen(200, 200, offset), { x: 10, y: 40 });
});

test('records tap duration, removes initial idle and preserves between-touch idle', () => {
  const decoder = new TouchDecoder(context);
  for (const item of [...touchEvents({ start: 9000 }), ...touchEvents({ start: 10000 })]) decoder.feed(item);
  assert.deepEqual(decoder.gestures[0], recording().gestures[0]);
  assert.equal(decoder.gestures[1].startMs, 1000);
  assert.equal(decoder.incomplete, false);
  validateRecording(recording(decoder.gestures));
});

test('records intermediate drag coordinates and final release', () => {
  const decoder = new TouchDecoder(context);
  const base = touchEvents();
  for (const item of [...base.slice(0, 4), event(1050, 3, 0x35, 500), event(1050, 0, 0, 0), ...base.slice(4)]) decoder.feed(item);
  assert.deepEqual(decoder.gestures[0].points, [
    { atMs: 0, x: 10, y: 40 }, { atMs: 50, x: 50, y: 40 }, { atMs: 100, x: 50, y: 40 },
  ]);
});

test('retains unchanged axes across later touches', () => {
  const decoder = new TouchDecoder(context);
  for (const item of touchEvents()) decoder.feed(item);
  for (const item of [event(2000, 3, 0x39, 8), event(2000, 3, 0x35, 500), event(2000, 0, 0, 0), event(2100, 3, 0x39, 0xffffffff), event(2100, 0, 0, 0)]) decoder.feed(item);
  assert.equal(decoder.gestures[1].points[0].y, 40);
});

test('refuses multitouch, lost events, missing axes and backwards timestamps', () => {
  const decoder = new TouchDecoder(context);
  for (const item of touchEvents().slice(0, 4)) decoder.feed(item);
  decoder.feed(event(1001, 3, 0x2f, 1));
  assert.throws(() => decoder.feed(event(1001, 3, 0x39, 9)), /Multitouch/);
  assert.throws(() => new TouchDecoder(context).feed(event(1000, 0, 3, 0)), /dropped/);
  const missing = new TouchDecoder(context);
  missing.feed(event(1000, 3, 0x39, 1));
  assert.throws(() => missing.feed(event(1000, 0, 0, 0)), /Missing initial/);
  const backwards = new TouchDecoder(context);
  backwards.feed(event(1000, 3, 0x35, 1));
  assert.throws(() => backwards.feed(event(999, 3, 0x36, 1)), /backwards/);
});

test('does not silently merge touches without release frame', () => {
  const decoder = new TouchDecoder(context);
  for (const item of touchEvents().slice(0, 5)) decoder.feed(item);
  assert.throws(() => decoder.feed(event(1101, 3, 0x39, 2)), /before release frame/);
});

test('classifies tap, hold, straight swipe, curve and reversing motion', () => {
  const gesture = recording().gestures[0];
  assert.equal(classify(gesture), 'tap');
  assert.equal(classify({ ...gesture, durationMs: 700 }), 'hold');
  assert.equal(classify({ points: [{ x: 0, y: 0 }, { x: 50, y: 50 }, { x: 100, y: 100 }] }), 'swipe');
  assert.equal(classify({ points: [{ x: 0, y: 0 }, { x: 0, y: 100 }, { x: 100, y: 100 }] }), 'path');
  assert.equal(classify({ points: [{ x: 0, y: 0 }, { x: 100, y: 100 }, { x: 10, y: 10 }] }), 'path');
  assert.equal(classify({ points: [{ x: 0, y: 0 }, { x: 80, y: 0 }, { x: 79.5, y: 0 }, { x: 79, y: 0 }, { x: 78.5, y: 0 }, { x: 100, y: 0 }] }), 'path');
});

test('validates complete recording before any execution', () => {
  assert.doesNotThrow(() => validateRecording(recording()));
  for (const mutate of [
    value => { value.complete = false; },
    value => { value.device.width = 0; },
    value => { value.device.touch.path = '/tmp/other; echo bad'; },
    value => { value.gestures[0].points[0].x = -1; },
    value => { value.gestures[0].points[1].atMs = 50; },
    value => { value.gestures[0].points[1].x = NaN; },
    value => { value.gestures.push(structuredClone(value.gestures[0])); },
  ]) {
    const value = recording();
    mutate(value);
    assert.throws(() => validateRecording(value));
  }
});

