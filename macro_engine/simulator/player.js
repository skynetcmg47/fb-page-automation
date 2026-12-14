import { setTimeout as delay } from 'node:timers/promises';
import { classify, validateRecording } from './events.js';
import { assertSameContext } from './adb.js';
import { keyboardCommand, playbackSteps, requireKeyboard, resolveTextValues, textPayloads } from './text.js';
import { replayNative } from './touch-replay.js';

export function describeRecording(recording) {
  validateRecording(recording);
  const counts = { tap: 0, hold: 0, swipe: 0, path: 0 };
  for (const gesture of recording.gestures) counts[classify(gesture)] += 1;
  const last = playbackSteps(recording).at(-1);
  return { ...counts, gestures: recording.gestures.length, durationMs: last.startMs + last.durationMs };
}

export async function replayTouches(adb, recording, { signal, data, log = console.log, sleep = delay } = {}) {
  validateRecording(recording);
  const values = resolveTextValues(recording, data);
  signal?.throwIfAborted();
  assertSameContext(recording.device, await adb.context(recording.device.touch.path));
  if (recording.textSteps?.length) await requireKeyboard(adb);
  if (adb.openReplay) return replayNative(adb, recording, values, { signal, log, sleep });
  if (recording.version === 3) throw new Error('Raw recordings require the native replay helper.');
  const help = await adb.shell(['input']);
  if (recording.gestures.some(gesture => classify(gesture) === 'path') && !help.includes('motionevent')) {
    throw new Error('Phone lacks input motionevent; curved paths cannot be replayed safely.');
  }
  let previousEnd = 0;
  let heldPoint = null;
  try {
    const steps = playbackSteps(recording);
    for (const [index, gesture] of steps.entries()) {
      signal?.throwIfAborted();
      await sleep(gesture.startMs - previousEnd, undefined, { signal });
      const display = await adb.display();
      for (const key of ['width', 'height', 'rotation']) {
        if (display[key] !== recording.device[key]) throw new Error('Screen size/rotation changed during playback.');
      }
      if (gesture.type !== 'gesture') {
        await requireKeyboard(adb);
        log(`Replaying ${index + 1}/${steps.length}: ${gesture.type}${gesture.name ? ` (${gesture.name})` : ''}`);
        if (gesture.type === 'text') {
          for (const payload of textPayloads(values.get(gesture.name))) {
            signal?.throwIfAborted();
            await keyboardCommand(adb, 'type', { payload });
          }
        } else if (gesture.type === 'action') {
          await keyboardCommand(adb, 'action', { action: String(gesture.action) });
        } else {
          await keyboardCommand(adb, 'hide');
        }
        await sleep(gesture.durationMs, undefined, { signal });
        previousEnd = gesture.startMs + gesture.durationMs;
        continue;
      }
      const kind = classify(gesture);
      const first = gesture.points[0];
      const last = gesture.points.at(-1);
      log(`Replaying ${index + 1}/${steps.length}: ${kind}`);
      if (kind === 'tap') {
        heldPoint = first;
        await adb.input(['tap', first.x, first.y]);
        heldPoint = null;
        await sleep(gesture.durationMs, undefined, { signal });
      } else if (kind === 'hold' || kind === 'swipe') {
        heldPoint = first;
        await adb.input(['swipe', first.x, first.y, kind === 'hold' ? first.x : last.x, kind === 'hold' ? first.y : last.y, Math.max(1, gesture.durationMs)], { timeout: gesture.durationMs + 15000 });
        heldPoint = null;
      } else {
        heldPoint = first;
        await adb.input(['motionevent', 'DOWN', first.x, first.y]);
        let previousTime = 0;
        for (const point of gesture.points.slice(1)) {
          await sleep(point.atMs - previousTime, undefined, { signal });
          previousTime = point.atMs;
          heldPoint = point;
          await adb.input(['motionevent', 'MOVE', point.x, point.y]);
        }
        await adb.input(['motionevent', 'UP', last.x, last.y]);
        heldPoint = null;
      }
      previousEnd = gesture.startMs + gesture.durationMs;
    }
  } catch (error) {
    if (heldPoint && help.includes('motionevent')) {
      try {
        await adb.input(['motionevent', 'CANCEL', heldPoint.x, heldPoint.y], { signal: undefined, timeout: 5000 });
      } catch {
        log('Could not cancel active touch. Inspect phone before continuing.');
      }
    } else if (heldPoint) {
      log('Phone lacks motion cancellation. Inspect phone for an active touch before continuing.');
    }
    throw error;
  }
}

