import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import { recordTouches } from '../../simulator/recorder.js';
import { classify } from '../../simulator/events.js';
import { context, event, rawLines, touchEvents } from './helpers.js';

function fakeStream(events, { unexpectedClose = false, initialState, touchStateProtocol = false, rawPrefix = '', tailOnStop = [] } = {}) {
  const child = new EventEmitter();
  child.stdout = new PassThrough();
  child.stderr = new PassThrough();
  child.kill = () => { setImmediate(() => child.emit('close', null, 'SIGTERM')); return true; };
  if (touchStateProtocol) {
    child.stdin = new PassThrough();
    child.stdin.once('finish', () => {
      child.stdout.write(rawLines(tailOnStop));
      setImmediate(() => child.emit('close', 0, null));
    });
  }
  const adb = {
    touchStateProtocol,
    async context() { return structuredClone(context); },
    async display() { return context; },
    stream() {
      setImmediate(() => {
        if (initialState) child.stdout.write('STUDIO_TOUCH_STATE ' + JSON.stringify(initialState) + '\n');
        if (rawPrefix) child.stdout.write(rawPrefix);
        child.stdout.write(rawLines(events));
        if (unexpectedClose) child.emit('close', 1, null);
      });
      return child;
    },
  };
  return adb;
}

test('native capture initializes actual slot coordinates before signaling ready', async () => {
  const events = touchEvents().filter(item => ![0x35, 0x36].includes(item.code));
  const initialState = { version: 1, slot: 0, slots: [{ x: 100, y: 200 }] };
  let ready = 0;
  const data = await recordTouches(fakeStream(events, { initialState, touchStateProtocol: true }), context, { seconds: 0.03, onReady: () => ready++, log: () => {} });
  assert.equal(ready, 1);
  assert.equal(data.complete, true);
  assert.deepEqual(data.gestures[0].points[0], { atMs: 0, x: 10, y: 40 });
  assert.equal(data.diagnostics.positionEvents, 0);
});

test('native capture rejects events received before initial slot state', async () => {
  let ready = false;
  const data = await recordTouches(fakeStream(touchEvents(), { touchStateProtocol: true }), context, { onReady: () => { ready = true; }, log: () => {} });
  assert.equal(data.complete, false);
  assert.equal(ready, false);
  assert.match(data.error, /before initial coordinates/);
});

test('native capture never signals ready from a timer without an initialization message', async () => {
  let ready = false;
  const data = await recordTouches(fakeStream([], { touchStateProtocol: true }), context, { seconds: 0.25, onReady: () => { ready = true; }, log: () => {} });
  assert.equal(ready, false);
  assert.equal(data.complete, false);
});

test('touch helper preparation failures do not start capture', async () => {
  const adb = fakeStream([]);
  adb.prepareTouchStream = async () => { throw new Error('Helper unavailable'); };
  await assert.rejects(recordTouches(adb, context, { log: () => {} }), /Helper unavailable/);
});

test('native capture rejects duplicate or malformed initialization', async () => {
  for (const rawPrefix of ['STUDIO_TOUCH_STATE {}\n', 'STUDIO_TOUCH_STATE invalid\n']) {
    const data = await recordTouches(fakeStream([], { touchStateProtocol: true, rawPrefix }), context, { log: () => {} });
    assert.equal(data.complete, false);
    assert.ok(data.error);
  }
  const initialState = { version: 1, slot: 0, slots: [{ x: 100, y: 200 }] };
  const data = await recordTouches(fakeStream([], { touchStateProtocol: true, initialState, rawPrefix: 'STUDIO_TOUCH_STATE {}\n' }), context, { log: () => {} });
  assert.equal(data.complete, false);
  assert.match(data.error, /Unexpected touch initialization/);
});

test('timed passive capture saves complete single-finger gesture', async () => {
  const data = await recordTouches(fakeStream(touchEvents()), context, { seconds: 0.03, log: () => {} });
  assert.equal(data.complete, true);
  assert.equal(data.gestures.length, 1);
  assert.equal(data.gestures[0].points[0].x, 10);
  assert.deepEqual(data.diagnostics, { events: 6, positionEvents: 2, frames: 2, touchStarts: 1, touchEnds: 1 });
});

test('capture with no touches cannot be replayed', async () => {
  const data = await recordTouches(fakeStream([]), context, { seconds: 0.02, log: () => {} });
  assert.equal(data.complete, false);
  assert.equal(data.gestures.length, 0);
  assert.match(data.error, /No touch events received/);
});

test('stopping with finger down invalidates recording', async () => {
  const data = await recordTouches(fakeStream(touchEvents().slice(0, 4)), context, { seconds: 0.02, log: () => {} });
  assert.equal(data.complete, false);
  assert.match(data.error, /finger still touching/);
});

test('disconnect invalidates even previously completed gestures', async () => {
  const data = await recordTouches(fakeStream(touchEvents(), { unexpectedClose: true }), context, { log: () => {} });
  assert.equal(data.gestures.length, 1);
  assert.equal(data.complete, false);
  assert.match(data.error, /unexpectedly/);
});

test('dropped input events are saved as failure, never retried', async () => {
  const data = await recordTouches(fakeStream([event(1000, 0, 3, 0)]), context, { log: () => {} });
  assert.equal(data.complete, false);
  assert.match(data.error, /dropped/);
});

test('Ctrl+C signal ends passive capture and saves completed actions', async () => {
  const controller = new AbortController();
  const adb = fakeStream(touchEvents());
  const pending = recordTouches(adb, context, { signal: controller.signal, log: message => {
    if (message.startsWith('Recorded gesture')) controller.abort();
  } });
  const data = await pending;
  assert.equal(data.complete, true);
  assert.equal(data.gestures.length, 1);
});

test('one-finger scrolling records movement until finger lifts', async () => {
  const base = touchEvents({ y: 900, duration: 500 });
  const scroll = [
    ...base.slice(0, 4),
    event(1200, 3, 0x36, 600), event(1200, 0, 0, 0),
    event(1400, 3, 0x36, 300), event(1400, 0, 0, 0),
    ...base.slice(4),
  ];
  const messages = [];
  const data = await recordTouches(fakeStream(scroll), context, { seconds: 0.03, log: message => messages.push(message) });
  assert.equal(data.complete, true);
  assert.equal(classify(data.gestures[0]), 'swipe');
  assert.equal(data.gestures[0].points.length, 4);
  assert.equal(data.diagnostics.touchStarts, 1);
  assert.equal(data.diagnostics.touchEnds, 1);
  assert.ok(messages.some(message => message.includes('(swipe)')));
});

test('raw capture keeps initial delay and makes each contact independent of removed keyboard coordinates', async () => {
  const initialState = { version: 1, timeMs: 500, slot: 0, slots: [{ x: 100, y: 200 }] };
  const events = touchEvents().filter(item => ![0x35, 0x36].includes(item.code));
  const data = await recordTouches(fakeStream(events, { initialState, touchStateProtocol: true }), context, { seconds: 0.03, log: () => {} });
  assert.equal(data.version, 3);
  assert.equal(data.complete, true);
  assert.equal(data.gestures[0].startMs, 500);
  assert.equal(data.frames[0].startMs, 500);
  assert.ok(data.frames[0].events.some(item => item.code === 0x35 && item.value === 100));
  assert.ok(data.frames[0].events.some(item => item.code === 0x36 && item.value === 200));
});

test('raw capture saves hardware typing and signed wheel events even without touches', async () => {
  const initialState = { version: 1, timeMs: 500, slot: 0, slots: [{ x: 100, y: 200 }] };
  const events = [event(600, 1, 30, 1), event(600, 0, 0, 0), event(650, 1, 30, 0), event(650, 0, 0, 0),
    event(700, 2, 8, 0xffffffff), event(700, 0, 0, 0)];
  const data = await recordTouches(fakeStream(events, { initialState, touchStateProtocol: true }), context, { seconds: 0.03, log: () => {} });
  assert.equal(data.complete, true);
  assert.equal(data.gestures.length, 0);
  assert.deepEqual(data.frames.map(frame => frame.events[0].value), [1, 0, -1]);
});

test('raw capture rejects held hardware keys at stop rather than saving a stuck-key macro', async () => {
  const initialState = { version: 1, timeMs: 500, slot: 0, slots: [{ x: 100, y: 200 }] };
  const data = await recordTouches(fakeStream([event(600, 1, 30, 1), event(600, 0, 0, 0)], { initialState, touchStateProtocol: true }), context, { seconds: 0.03, log: () => {} });
  assert.equal(data.complete, false);
  assert.match(data.error, /active touches or keys/);
});

test('graceful capture stop drains final release frame instead of dropping buffered input', async () => {
  const initialState = { version: 1, timeMs: 500, slot: 0, slots: [{ x: 100, y: 200 }] };
  const events = touchEvents();
  const data = await recordTouches(fakeStream(events.slice(0, 4), { initialState, touchStateProtocol: true, tailOnStop: events.slice(4) }), context,
    { seconds: 0.03, log: () => {} });
  assert.equal(data.complete, true);
  assert.equal(data.gestures.length, 1);
  assert.equal(data.gestures[0].durationMs, 100);
});

