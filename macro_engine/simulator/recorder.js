import { createInterface } from 'node:readline';
import { TouchDecoder, classify, parseEvent, validateRecording } from './events.js';
import { assertSameContext } from './adb.js';
import { compileTextCapture, keyboardCommand, requireKeyboard } from './text.js';
import { rawFrame } from './raw.js';

export async function recordTouches(adb, context, { signal, seconds, captureText = false, onReady = () => {}, log = console.log } = {}) {
  signal?.throwIfAborted();
  if (adb.prepareTouchStream) await adb.prepareTouchStream(context.touch.path);
  signal?.throwIfAborted();
  if (captureText) {
    await requireKeyboard(adb);
    await keyboardCommand(adb, 'start');
  }
  const decoder = new TouchDecoder(context);
  let initialState;
  const frames = [];
  let pendingFrame = [];
  let rawCount = 0;
  let child;
  try {
    child = adb.stream(context.touch.path);
  } catch (error) {
    if (captureText) await keyboardCommand(adb, 'clear').catch(() => {});
    throw error;
  }
  const lines = createInterface({ input: child.stdout, crlfDelay: Infinity });
  const diagnostics = { events: 0, positionEvents: 0, frames: 0, touchStarts: 0, touchEnds: 0 };
  let failure;
  let requestedStop = false;
  let stderr = '';
  let checking = false;
  let stopTimer;
  const stop = error => {
    failure ??= error;
    if (requestedStop) return;
    requestedStop = true;
    if (child.stdin) {
      child.stdin.end();
      stopTimer = setTimeout(() => child.kill('SIGTERM'), 5000);
    } else child.kill('SIGTERM');
  };
  const stopped = () => stop();
  child.stdin?.on('error', error => { if (!requestedStop) stop(error); });
  signal?.addEventListener('abort', stopped, { once: true });
  child.stderr.on('data', data => { stderr = (stderr + data.toString()).slice(-4000); });
  const closed = new Promise(resolve => {
    child.once('error', error => { failure ??= error; resolve(); });
    child.once('close', (code, childSignal) => {
      if (!requestedStop || (adb.touchStateProtocol && code !== 0)) failure ??= new Error(`Touch stream ended unexpectedly (${code ?? childSignal}). ${stderr.trim()}`);
      resolve();
    });
  });
  let initialized = !adb.touchStateProtocol;
  const readyTimer = setTimeout(() => {
    if (requestedStop) return;
    if (adb.touchStateProtocol) stop(new Error('Touch stream initialization timed out.'));
    else onReady();
  }, adb.touchStateProtocol ? 10_000 : 200);
  lines.on('line', line => {
    if (!line.trim()) return;
    if (line.startsWith('STUDIO_TOUCH_STATE ')) {
      try {
        if (initialized) throw new Error('Unexpected touch initialization message.');
        initialState = JSON.parse(line.slice('STUDIO_TOUCH_STATE '.length));
        decoder.initialize(initialState);
        initialized = true;
        clearTimeout(readyTimer);
        if (!requestedStop) onReady();
      } catch (error) { stop(error); }
      return;
    }
    if (!initialized) return stop(new Error('Touch events arrived before initial coordinates.'));
    const event = parseEvent(line);
    if (!event) return stop(new Error(`Unrecognized touch event output: ${line.slice(0, 180)}`));
    try {
      diagnostics.events += 1;
      if (event.type === 3 && [0x35, 0x36].includes(event.code)) diagnostics.positionEvents += 1;
      if (event.type === 0 && event.code === 0) diagnostics.frames += 1;
      if (event.type === 3 && event.code === 0x39) {
        if (event.value === 0xffffffff) diagnostics.touchEnds += 1;
        else diagnostics.touchStarts += 1;
      }
      if (diagnostics.events === 1) log('Touch stream active: input events received. One-finger scrolling is supported.');
      const count = decoder.gestures.length;
      decoder.feed(event);
      if (initialState?.timeMs !== undefined) {
        const raw = rawFrame(event);
        if (raw) {
          pendingFrame.push(raw);
          rawCount += 1;
          if (pendingFrame.length > 256 || rawCount > 200000) throw new Error('Raw event limit reached.');
        }
        if (event.type === 0 && event.code === 0 && pendingFrame.length) {
          if (pendingFrame.some(item => item.type === 3 && item.code === 0x39 && item.value >= 0)) {
            const active = [...decoder.slots.entries()].find(([, slot]) => slot.active);
            if (active) {
              const [selected, slot] = active;
              pendingFrame.push({ type: 3, code: 0x2f, value: selected },
                { type: 3, code: 0x35, value: slot.x }, { type: 3, code: 0x36, value: slot.y });
            }
          }
          frames.push({ startMs: Math.round(event.timeMs - decoder.origin), events: pendingFrame });
          pendingFrame = [];
          if (frames.length > 100000) throw new Error('Raw frame limit reached.');
        }
      }
      if (decoder.gestures.length > count) {
        const gesture = decoder.gestures.at(-1);
        log(`Recorded gesture ${decoder.gestures.length} (${classify(gesture)}): ${gesture.points.length} points, ${gesture.durationMs} ms`);
      }
      if (decoder.gestures.length > 10000) stop(new Error('Gesture limit reached.'));
    } catch (error) {
      stop(error);
    }
  });
  const watcher = setInterval(async () => {
    if (checking || requestedStop) return;
    checking = true;
    try {
      const display = await adb.display();
      for (const key of ['width', 'height', 'rotation']) {
        if (display[key] !== context[key]) throw new Error('Display changed during recording. Keep orientation/size fixed.');
      }
      if (captureText) await requireKeyboard(adb);
    } catch (error) {
      if (!requestedStop) stop(error);
    } finally {
      checking = false;
    }
  }, 2000);
  const idleNotice = setTimeout(() => {
    if (!requestedStop && diagnostics.events === 0) {
      log(`No touch events received yet from ${context.touch.path}. Touch or scroll on phone; if nothing appears, stop and check the input device.`);
    }
  }, 5000);
  const timer = seconds ? setTimeout(stopped, seconds * 1000) : null;
  try {
    if (signal?.aborted) stop();
    await closed;
    if (!failure) assertSameContext(context, await adb.context(context.touch.path));
  } catch (error) {
    failure ??= error;
  } finally {
    clearInterval(watcher);
    clearTimeout(readyTimer);
    clearTimeout(idleNotice);
    clearTimeout(timer);
    clearTimeout(stopTimer);
    signal?.removeEventListener('abort', stopped);
    lines.close();
  }
  if (decoder.incomplete) failure ??= new Error('Stopped with finger still touching screen. Recording is incomplete.');
  let captured;
  if (captureText) {
    try {
      captured = await keyboardCommand(adb, 'stop');
      await requireKeyboard(adb);
    } catch (error) {
      failure ??= error;
    }
  }
  if (!failure && pendingFrame.length) failure = new Error('Stopped during an incomplete input frame.');
  if (!failure && decoder.gestures.length === 0 && frames.length === 0) {
    failure = new Error(diagnostics.events === 0
      ? `No touch events received from ${context.touch.path}. Scrolling is supported; check the selected input device or raw-event access.`
      : `Received ${diagnostics.events} events but no complete finger-down/up sequence. Lift finger before starting and stopping.`);
  }
  const recording = {
    version: initialState?.timeMs !== undefined ? 3 : captureText ? 2 : 1,
    complete: !failure && (decoder.gestures.length > 0 || frames.length > 0),
    recordedAt: new Date().toISOString(),
    device: context,
    gestures: decoder.gestures,
    diagnostics,
    ...(initialState?.timeMs !== undefined ? { frames, initialState, textSteps: [] } : {}),
    ...(failure ? { error: failure.message } : {}),
  };
  if (captureText && !failure) {
    try {
      const result = compileTextCapture(decoder.gestures, decoder.origin, captured, { preserveEdits: recording.version === 3 });
      recording.gestures = result.gestures;
      recording.textSteps = result.textSteps;
      if (recording.frames) recording.frames = frames.flatMap(frame => {
        const keyboard = result.skippedGestures.some(gesture => frame.startMs >= gesture.startMs &&
          frame.startMs <= gesture.startMs + gesture.durationMs + 1);
        const events = keyboard ? frame.events.filter(item => item.type !== 3 && !(item.type === 1 && [325, 330].includes(item.code))) : frame.events;
        return events.length ? [{ ...frame, events }] : [];
      });
      diagnostics.keyboardGesturesSkipped = result.keyboardGesturesSkipped;
    } catch (error) {
      recording.complete = false;
      recording.error = error.message;
    }
  }
  if (recording.complete) {
    try {
      validateRecording(recording);
    } catch (error) {
      recording.complete = false;
      recording.error = error.message;
    }
  }
  return recording;
}

