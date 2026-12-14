export const KEYBOARD_ID = 'local.androidtools.recorder/.RecorderKeyboard';
const URI = 'content://local.androidtools.recorder.bridge';

export function validText(value) {
  return typeof value === 'string' && value.length <= 16384 && !value.includes('\0') && value.isWellFormed();
}

export function textPayloads(value) {
  const chunks = [];
  let chunk = '';
  let bytes = 0;
  for (const character of value) {
    const size = Buffer.byteLength(character, 'utf8');
    if (bytes + size > 4096) { chunks.push(Buffer.from(chunk, 'utf8').toString('base64')); chunk = ''; bytes = 0; }
    chunk += character;
    bytes += size;
  }
  if (chunk || !chunks.length) chunks.push(Buffer.from(chunk, 'utf8').toString('base64'));
  return chunks;
}

export async function keyboardCommand(adb, method, extras = {}, options) {
  const args = ['content', 'call', '--uri', URI, '--method', method];
  for (const [name, value] of Object.entries(extras)) args.push('--extra', `${name}:s:${value}`);
  const output = await adb.shell(args, options);
  const encoded = output.match(/\bresult=([A-Za-z0-9+/=]+)/)?.[1];
  if (!encoded) throw new Error('Recorder keyboard unavailable. Retry recording or replay to configure it automatically; use Repair recorder keyboard in Setup if needed.');
  const result = JSON.parse(Buffer.from(encoded, 'base64').toString('utf8'));
  if (result.protocol !== 1 || result.ok !== true) throw new Error(result.error || 'Android rejected keyboard command; playback stopped.');
  return result;
}

export async function requireKeyboard(adb, options) {
  const current = (await adb.shell(['settings', 'get', 'secure', 'default_input_method'], options)).trim();
  if (![KEYBOARD_ID, 'local.androidtools.recorder/local.androidtools.recorder.RecorderKeyboard'].includes(current)) {
    throw new Error('Recorder keyboard is not selected. Retry recording or replay to select it automatically.');
  }
  return keyboardCommand(adb, 'status', {}, options);
}

export function playbackSteps(recording) {
  return [
    ...(recording.version === 3 ? recording.frames.map(frame => ({ type: 'frame', durationMs: 0, ...frame }))
      : recording.gestures.map(gesture => ({ type: 'gesture', ...gesture }))),
    ...(recording.textSteps ?? []),
  ].sort((left, right) => left.startMs - right.startMs || Number(right.type === 'gesture') - Number(left.type === 'gesture'));
}

export function validateTextSteps(recording) {
  if (recording.version === 1) {
    if (recording.textSteps !== undefined) throw new Error('Text steps require recording version 2.');
    return;
  }
  if (!Array.isArray(recording.textSteps) || recording.textSteps.length > 10000) throw new Error('Invalid text steps.');
  const names = new Set();
  for (const step of recording.textSteps) {
    if (!step || !['text', 'action', 'hide'].includes(step.type) ||
        !Number.isSafeInteger(step.startMs) || step.startMs < 0 || step.startMs > 86400000 ||
        !Number.isSafeInteger(step.durationMs) || step.durationMs < 0 || step.durationMs > 300000) {
      throw new Error('Invalid text step timing/type.');
    }
    if (step.type === 'text') {
      if (!/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(step.name) || names.has(step.name) || !validText(step.text)) {
        throw new Error('Invalid text value or duplicate variable name.');
      }
      names.add(step.name);
      if (step.operations !== undefined) {
        if (recording.version !== 3 || !Array.isArray(step.operations) || !step.operations.length || step.operations.length > 10000) throw new Error('Invalid captured text operations.');
        let previous = 0;
        let text = '';
        for (const operation of step.operations) {
          if (!operation || !Number.isSafeInteger(operation.atMs) || operation.atMs < previous || operation.atMs > step.durationMs) throw new Error('Invalid text operation timing.');
          previous = operation.atMs;
          if (operation.kind === 'edit' && validText(operation.text)) text += operation.text;
          else if (operation.kind === 'delete' && text.length) text = [...text].slice(0, -1).join('');
          else throw new Error('Invalid text operation.');
          if (text.length > 16384) throw new Error('Captured text exceeds size limit.');
        }
        if (step.operations[0].atMs !== 0 || previous !== step.durationMs || text !== step.text) throw new Error('Text operations do not match recorded value/timing.');
      }
    } else if (step.durationMs !== 0 || (step.type === 'action' && (!Number.isInteger(step.action) || step.action < 2 || step.action > 7))) {
      throw new Error('Invalid keyboard action.');
    }
  }
  const steps = playbackSteps(recording);
  if (!steps.length || steps.length > (recording.version === 3 ? 110000 : 10000)) throw new Error('Recording contains no steps or exceeds step limit.');
  let end = 0;
  for (const step of steps) {
    if (step.startMs < end || step.startMs + step.durationMs > 86400000) throw new Error('Overlapping or oversized text/gesture timeline.');
    end = step.startMs + step.durationMs;
  }
}

export function resolveTextValues(recording, data) {
  if (data !== undefined && (!data || typeof data !== 'object' || Array.isArray(data))) throw new Error('Text data must be a JSON object.');
  const values = new Map();
  for (const step of recording.textSteps ?? []) {
    if (step.type === 'text') values.set(step.name, step.text);
  }
  for (const [name, value] of Object.entries(data ?? {})) {
    if (!values.has(name)) throw new Error(`Unknown text variable: ${name}`);
    if (!validText(value)) throw new Error(`Text variable ${name} must be a string, at most 16384 characters, without NUL or broken Unicode.`);
    values.set(name, value);
  }
  return values;
}

export function compileTextCapture(gestures, origin, capture, { preserveEdits = false } = {}) {
  if (!Array.isArray(capture.events) || capture.events.length > 10000) throw new Error('Invalid keyboard capture.');
  if (origin === null || origin === undefined) throw new Error('No physical touches recorded for text capture.');
  const keyboardTouches = capture.events.filter(event => event.kind === 'keyboardTouch');
  const skipped = new Set();
  for (const touch of keyboardTouches) {
    if (!Number.isFinite(touch.startMs) || !Number.isFinite(touch.endMs) || touch.endMs < touch.startMs) throw new Error('Invalid keyboard touch timing.');
    const matches = gestures.map((gesture, index) => ({ gesture, index })).filter(({ gesture, index }) => !skipped.has(index) &&
      Math.abs(origin + gesture.startMs - touch.startMs) <= 16 &&
      Math.abs(origin + gesture.startMs + gesture.durationMs - touch.endMs) <= 32);
    if (matches.length !== 1) throw new Error('Cannot match keyboard touch to raw coordinates. Recording is unsafe to replay.');
    skipped.add(matches[0].index);
  }
  const filtered = gestures.filter((gesture, index) => !skipped.has(index));
  const items = [
    ...filtered.map(gesture => ({ kind: 'gesture', atMs: origin + gesture.startMs, gesture })),
    ...capture.events.filter(event => event.kind !== 'keyboardTouch'),
  ].sort((left, right) => left.atMs - right.atMs);
  const textSteps = [];
  let pending;
  let count = 0;
  const flush = () => {
    if (!pending) return;
    textSteps.push({ type: 'text', name: `text${++count}`, text: pending.text, startMs: pending.startMs, durationMs: pending.endMs - pending.startMs,
      ...(preserveEdits ? { operations: pending.operations } : {}) });
    pending = undefined;
  };
  for (const item of items) {
    if (!Number.isFinite(item.atMs) || item.atMs < origin - 32) {
      if (item.kind === 'focus') continue;
      throw new Error('Keyboard and touch timestamps do not match.');
    }
    const startMs = Math.max(0, Math.round(item.atMs - origin));
    if (item.kind === 'edit' || item.kind === 'delete') {
      if (pending && pending.session !== item.session) flush();
      pending ??= { text: '', startMs, endMs: startMs, session: item.session, operations: [] };
      if (item.kind === 'edit') {
        if (!validText(item.text)) throw new Error('Invalid captured text.');
        pending.text += item.text;
      } else {
        if (!pending.text.length) throw new Error('Deletion touches pre-existing text. Start with empty fields; do not move cursor during typing.');
        pending.text = [...pending.text].slice(0, -1).join('');
      }
      pending.endMs = startMs;
      pending.operations.push({ kind: item.kind, atMs: startMs - pending.startMs, ...(item.kind === 'edit' ? { text: item.text } : {}) });
    } else {
      flush();
      if (item.kind === 'action') textSteps.push({ type: 'action', action: Number(item.text), startMs, durationMs: 0 });
      else if (item.kind === 'hide') textSteps.push({ type: 'hide', startMs, durationMs: 0 });
      else if (!['gesture', 'focus'].includes(item.kind)) throw new Error(`Unsupported keyboard event: ${item.kind}`);
    }
  }
  flush();
  return { gestures: filtered, textSteps, keyboardGesturesSkipped: skipped.size,
    skippedGestures: gestures.filter((gesture, index) => skipped.has(index)) };
}

