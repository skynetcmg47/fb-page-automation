import test from 'node:test';
import assert from 'node:assert/strict';
import { gestureFrames, validateFrames } from '../../simulator/raw.js';
import { validateRecording, TouchDecoder } from '../../simulator/events.js';
import { replayTouches } from '../../simulator/player.js';
import { replayNative, TouchReplay, textReplayPlan } from '../../simulator/touch-replay.js';
import { context, recording } from './helpers.js';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';

const silent = () => {};
const state = { version: 1, timeMs: 1000, slot: 0, slots: [{ x: 100, y: 200 }] };
const raw = () => ({ ...recording(), version: 3, initialState: structuredClone(state), textSteps: [],
  frames: gestureFrames(recording().gestures[0], context) });

test('raw frames retain tap contact duration, stationary holds and every nonuniform scroll sample', () => {
  const gesture = { startMs: 45, durationMs: 240, points: [
    { atMs: 0, x: 10, y: 40 }, { atMs: 10, x: 10, y: 90 },
    { atMs: 200, x: 10, y: 130 }, { atMs: 240, x: 10, y: 130 },
  ] };
  const frames = gestureFrames(gesture, context);
  assert.deepEqual(frames.map(frame => frame.startMs), [45, 55, 245, 285, 285]);
  assert.equal(frames[0].events.find(event => event.code === 0x39).value, 1);
  assert.equal(frames.at(-1).events[0].value, -1);
  assert.deepEqual(frames[2].events.map(event => event.value), [100, 650]);
});

test('capture origin preserves delay before first user action', () => {
  const decoder = new TouchDecoder(context);
  decoder.initialize(state);
  decoder.feed({ timeMs: 1450, type: 3, code: 0x39, value: 1 });
  decoder.feed({ timeMs: 1450, type: 0, code: 0, value: 0 });
  decoder.feed({ timeMs: 1550, type: 3, code: 0x39, value: 0xffffffff });
  decoder.feed({ timeMs: 1550, type: 0, code: 0, value: 0 });
  assert.equal(decoder.gestures[0].startMs, 450);
});

test('raw recordings validate hardware input and wheel-only macros, including signed direction', () => {
  const data = { ...raw(), gestures: [], frames: [
    { startMs: 5, events: [{ type: 2, code: 8, value: -3 }] },
    { startMs: 10, events: [{ type: 1, code: 30, value: 1 }] },
    { startMs: 50, events: [{ type: 1, code: 30, value: 0 }] },
  ] };
  assert.equal(validateRecording(data), data);
  for (const event of [{ type: 2, code: 0, value: 5 }, { type: 0, code: 3, value: 0 }, { type: 3, code: 0x35, value: 1001 }]) {
    assert.throws(() => validateFrames({ ...data, frames: [{ startMs: 0, events: [event] }] }));
  }
  assert.throws(() => validateFrames({ ...data, frames: data.frames.slice(0, 2) }), /active/);
  const reversed = structuredClone(data);
  reversed.frames[2].startMs = 1;
  assert.throws(() => validateFrames(reversed), /timing/);
});

test('native playback batches double clicks and scrolls instead of starting one ADB process per point', async () => {
  const data = recording();
  data.gestures.push({ ...structuredClone(data.gestures[0]), startMs: 160 });
  const batches = [];
  let closed = false;
  const adb = {
    async context() { return context; },
    async openReplay() { return { ready: Promise.resolve(), async batch(frames) { batches.push(frames); }, async close() { closed = true; } }; },
  };
  await replayTouches(adb, data, { log: silent, sleep: async () => {} });
  assert.equal(batches.length, 1);
  assert.deepEqual(batches[0].map(frame => frame.startMs), [0, 100, 100, 160, 260, 260]);
  assert.equal(closed, true);
});

test('native replay keeps original raw frame values and seeds unchanged initial axes', async () => {
  const batches = [];
  const adb = { async openReplay() { return { ready: Promise.resolve(), async batch(frames) { batches.push(frames); }, async close() {} }; } };
  const data = raw();
  await replayNative(adb, data, new Map(), { log: silent, sleep: async () => {} });
  assert.deepEqual(batches[1], data.frames.map(frame => ({ type: 'frame', durationMs: 0, ...frame })));
  assert.ok(batches[0][0].events.some(event => event.code === 0x35 && event.value === 100));
});

test('native helper failure closes session and never falls back to lossy input commands', async () => {
  let closed = false;
  const adb = { async context() { return context; }, async openReplay() {
    return { ready: Promise.resolve(), async batch() { throw new Error('Disconnected'); }, async close() { closed = true; } };
  }, async input() { assert.fail('Lossy fallback'); } };
  await assert.rejects(replayTouches(adb, recording(), { log: silent }), /Disconnected/);
  assert.equal(closed, true);
});

function childProcess() {
  const child = new EventEmitter();
  child.stdin = new PassThrough(); child.stdout = new PassThrough(); child.stderr = new PassThrough();
  child.kill = () => child.emit('close', 1);
  child.stdin.on('finish', () => child.emit('close', 0));
  return child;
}

test('native protocol sends exact event deadlines and SYN_REPORT frame boundaries', async () => {
  const child = childProcess();
  const replay = new TouchReplay(child);
  child.stdout.write('STUDIO_REPLAY_READY\n');
  await replay.ready;
  const pending = replay.batch([{ startMs: 500, events: [{ type: 2, code: 8, value: -1 }] },
    { startMs: 550, events: [{ type: 1, code: 30, value: 0 }] }]);
  assert.equal(child.stdin.read().toString(), 'B 4\n0 2 8 -1\n0 0 0 0\n50 1 30 0\n50 0 0 0\n');
  child.stdout.write('STUDIO_REPLAY_DONE\n');
  await pending;
  await replay.close();
});

test('aborting native replay closes input pipe for on-device touch/key release', async () => {
  const child = childProcess();
  const controller = new AbortController();
  const replay = new TouchReplay(child, { signal: controller.signal });
  child.stdout.write('STUDIO_REPLAY_READY\n');
  await replay.ready;
  const pending = replay.batch(raw().frames);
  controller.abort(new Error('Stopped'));
  await assert.rejects(pending, /Stopped/);
  assert.equal(child.stdin.writableEnded, true);
  await replay.close();
});

test('native text replay preserves edits, deletion and timestamps without compounding ADB latency', async () => {
  const data = raw();
  data.textSteps = [{ type: 'text', name: 'text1', text: 'a', startMs: 300, durationMs: 200, operations: [
    { kind: 'edit', text: 'a', atMs: 0 }, { kind: 'edit', text: 'b', atMs: 100 }, { kind: 'delete', atMs: 200 },
  ] }];
  validateRecording(data);
  let time = 0;
  const sent = [];
  const adb = {
    async openReplay() { return { ready: Promise.resolve(), async batch(frames) { time += frames.at(-1).startMs - frames[0].startMs; }, async close() {} }; },
    async shell(args) {
      const atMs = time;
      time += 10;
      if (args[0] === 'settings') return 'local.androidtools.recorder/.RecorderKeyboard';
      const method = args[5];
      if (method !== 'status') sent.push({ method, atMs, text: args[7] ? Buffer.from(args[7].slice('payload:s:'.length), 'base64').toString() : undefined });
      return 'Bundle[{result=' + Buffer.from(JSON.stringify({ protocol: 1, ok: true })).toString('base64') + '}]';
    },
  };
  await replayNative(adb, data, new Map([['text1', 'a']]), { log: silent, clock: () => time, sleep: async duration => { time += duration; } });
  assert.deepEqual(sent, [{ method: 'type', atMs: 300, text: 'a' }, { method: 'type', atMs: 400, text: 'b' }, { method: 'delete', atMs: 500, text: undefined }]);
  sent.length = 0; time = 0;
  await replayNative(adb, data, new Map([['text1', 'NEW']]), { log: silent, clock: () => time, sleep: async duration => { time += duration; } });
  assert.deepEqual(sent.map(item => [item.method, item.text]), [['type', 'NEW']]);
  const broken = structuredClone(data);
  broken.textSteps[0].operations[1].text = 'wrong';
  assert.throws(() => validateRecording(broken), /do not match/);
});

test('failed native protocol never accepts another batch', async () => {
  const child = childProcess();
  const replay = new TouchReplay(child);
  child.stdout.write('STUDIO_REPLAY_READY\n');
  await replay.ready;
  child.stdout.write('CORRUPTED\n');
  await assert.rejects(replay.batch(raw().frames), /Unexpected/);
  assert.equal(child.stdin.read(), null);
  await replay.close();
});

test('native protocol preloads frames before arming common Android clock', async () => {
  const child = childProcess();
  const replay = new TouchReplay(child);
  child.stdout.write('STUDIO_REPLAY_READY 1234\n');
  await replay.ready;
  assert.equal(replay.pid, 1234);
  const prepared = replay.prepare([{ startMs: 50, events: [{ type: 1, code: 30, value: 1 }] }]);
  assert.equal(child.stdin.read().toString(), 'P 2\n0 1 30 1\n0 0 0 0\n');
  child.stdout.write('STUDIO_REPLAY_LOADED\n');
  await prepared;
  const running = replay.run(1050, 50);
  assert.equal(child.stdin.read().toString(), 'R 1050\n');
  child.stdout.write('STUDIO_REPLAY_DONE\n');
  await running;
  await replay.close();
});

test('timed text plan retains deletion order and separates replacement data from saved defaults', () => {
  const data = raw();
  data.textSteps = [{ type: 'text', name: 'text1', text: 'a', startMs: 300, durationMs: 200, operations: [
    { kind: 'edit', text: 'a', atMs: 0 }, { kind: 'edit', text: 'b', atMs: 100 }, { kind: 'delete', atMs: 200 },
  ] }, { type: 'action', startMs: 600, durationMs: 0, action: 3 }];
  assert.deepEqual(textReplayPlan(data, new Map([['text1', 'a']])), [
    { kind: 'type', text: 'a', atMs: 300, group: 0 }, { kind: 'type', text: 'b', atMs: 400, group: 0 },
    { kind: 'delete', atMs: 500, group: 0 }, { kind: 'action', action: 3, atMs: 600, group: 1 },
  ]);
  assert.deepEqual(textReplayPlan(data, new Map([['text1', 'NEW']])), [
    { kind: 'type', text: 'NEW', atMs: 300, group: 0 }, { kind: 'action', action: 3, atMs: 600, group: 1 },
  ]);
  assert.equal(data.textSteps[0].text, 'a');
});

test('native text uses one preloaded device schedule, not one ADB process per character', async () => {
  const data = raw();
  data.textSteps = [{ type: 'text', name: 'text1', text: 'ab', startMs: 300, durationMs: 100,
    operations: [{ kind: 'edit', text: 'a', atMs: 0 }, { kind: 'edit', text: 'b', atMs: 100 }] }];
  const calls = [];
  let payload = '';
  let polled = false;
  let closed = false;
  const adb = {
    async openReplay() { return { pid: 1234, ready: Promise.resolve(), async batch() {},
      async prepare(frames) { calls.push(['prepare', frames.length]); }, async run(origin) { calls.push(['run', origin]); }, async close() { closed = true; } }; },
    async shell(args, options) {
      if (args[0] === 'settings') return 'local.androidtools.recorder/.RecorderKeyboard';
      const method = args[5]; calls.push([method, options]);
      const extras = Object.fromEntries(args.slice(6).filter(value => value !== '--extra').map(value => { const [name, , ...contents] = value.split(':'); return [name, contents.join(':')]; }));
      if (method === 'load-playback') payload += Buffer.from(extras.payload, 'base64').toString();
      let result = { timedReplay: true };
      if (method === 'arm-playback') { assert.equal(extras.pid, '1234'); result = { startedAt: 10000 }; }
      if (method === 'playback-status') { result = { state: polled ? 'complete' : 'playing' }; polled = true; }
      return 'Bundle[{result=' + Buffer.from(JSON.stringify({ protocol: 1, ok: true, ...result })).toString('base64') + '}]';
    },
  };
  await replayNative(adb, data, new Map([['text1', 'ab']]), { log: silent, sleep: async () => {} });
  assert.deepEqual(JSON.parse(payload), textReplayPlan(data, new Map([['text1', 'ab']])));
  assert.ok(calls.some(call => call[0] === 'run' && call[1] === 10000));
  assert.equal(calls.some(call => ['type', 'delete'].includes(call[0])), false);
  assert.ok(calls.some(call => call[0] === 'cancel-playback' && Object.hasOwn(call[1], 'signal') && call[1].signal === undefined));
  assert.equal(closed, true);
});
