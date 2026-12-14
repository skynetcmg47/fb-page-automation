import test from 'node:test';
import assert from 'node:assert/strict';
import { describeRecording, replayTouches } from '../../simulator/player.js';
import { context, recording } from './helpers.js';

function fakeAdb() {
  const calls = [];
  return {
    calls,
    async context() { return structuredClone(context); },
    async display() { return context; },
    async shell() { return 'motionevent DOWN UP MOVE CANCEL'; },
    async input(args, options) { calls.push({ args, options }); },
  };
}

const silent = () => {};

test('summary shows coordinate replay types', () => {
  assert.deepEqual(describeRecording(recording()), { tap: 1, hold: 0, swipe: 0, path: 0, gestures: 1, durationMs: 100 });
});

test('replays taps and preserves idle intervals without controlling host input', async () => {
  const adb = fakeAdb();
  const data = recording();
  data.gestures.push({ ...structuredClone(data.gestures[0]), startMs: 600 });
  const waits = [];
  await replayTouches(adb, data, { sleep: async duration => waits.push(duration), log: silent });
  assert.deepEqual(adb.calls.map(call => call.args), [['tap', 10, 40], ['tap', 10, 40]]);
  assert.deepEqual(waits, [0, 100, 500, 100]);
});

test('native swipes and holds get sufficient ADB timeout', async () => {
  const adb = fakeAdb();
  const data = recording([{ startMs: 0, durationMs: 20000, points: [{ atMs: 0, x: 10, y: 10 }, { atMs: 20000, x: 90, y: 190 }] }]);
  await replayTouches(adb, data, { sleep: async () => {}, log: silent });
  assert.deepEqual(adb.calls[0].args, ['swipe', 10, 10, 90, 190, 20000]);
  assert.equal(adb.calls[0].options.timeout, 35000);
});

test('curved paths keep intermediate points in a continuous DOWN/MOVE/UP sequence', async () => {
  const adb = fakeAdb();
  const data = recording([{ startMs: 0, durationMs: 200, points: [{ atMs: 0, x: 10, y: 10 }, { atMs: 100, x: 10, y: 100 }, { atMs: 200, x: 90, y: 100 }] }]);
  await replayTouches(adb, data, { sleep: async () => {}, log: silent });
  assert.deepEqual(adb.calls.map(call => call.args), [
    ['motionevent', 'DOWN', 10, 10], ['motionevent', 'MOVE', 10, 100], ['motionevent', 'MOVE', 90, 100], ['motionevent', 'UP', 90, 100],
  ]);
});

test('mismatched phone or display causes zero input commands', async () => {
  const adb = fakeAdb();
  adb.context = async () => ({ ...context, serial: 'WRONG_PHONE' });
  await assert.rejects(replayTouches(adb, recording(), { sleep: async () => {}, log: silent }), /serial changed/);
  assert.equal(adb.calls.length, 0);
  adb.context = async () => context;
  adb.display = async () => ({ ...context, rotation: 1 });
  await assert.rejects(replayTouches(adb, recording(), { sleep: async () => {}, log: silent }), /changed/);
  assert.equal(adb.calls.length, 0);
});

test('refuses incomplete recordings and unsupported curved replay before input', async () => {
  const adb = fakeAdb();
  await assert.rejects(replayTouches(adb, { ...recording(), complete: false }), /incomplete/);
  adb.shell = async () => 'tap swipe';
  const data = recording([{ startMs: 0, durationMs: 200, points: [{ atMs: 0, x: 10, y: 10 }, { atMs: 100, x: 10, y: 100 }, { atMs: 200, x: 90, y: 100 }] }]);
  await assert.rejects(replayTouches(adb, data), /lacks/);
  assert.equal(adb.calls.length, 0);
});

test('failed curved motion is cancelled, not retried', async () => {
  const adb = fakeAdb();
  adb.input = async (args, options) => {
    adb.calls.push({ args, options });
    if (args[1] === 'MOVE') throw new Error('Disconnected');
  };
  const data = recording([{ startMs: 0, durationMs: 200, points: [{ atMs: 0, x: 10, y: 10 }, { atMs: 100, x: 10, y: 100 }, { atMs: 200, x: 90, y: 100 }] }]);
  await assert.rejects(replayTouches(adb, data, { sleep: async () => {}, log: silent }), /Disconnected/);
  assert.equal(adb.calls.length, 3);
  assert.equal(adb.calls[2].args[1], 'CANCEL');
  assert.equal(Object.hasOwn(adb.calls[2].options, 'signal'), true);
  assert.equal(adb.calls[2].options.signal, undefined);
});

test('aborted replay sends no touches', async () => {
  const adb = fakeAdb();
  const controller = new AbortController();
  controller.abort(new Error('Stopped'));
  await assert.rejects(replayTouches(adb, recording(), { signal: controller.signal }), /Stopped/);
  assert.equal(adb.calls.length, 0);
});

