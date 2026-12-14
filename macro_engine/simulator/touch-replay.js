import { createInterface } from 'node:readline';
import { randomUUID } from 'node:crypto';
import { setTimeout as delay } from 'node:timers/promises';
import { gestureFrames } from './raw.js';
import { playbackSteps, keyboardCommand, requireKeyboard, textPayloads } from './text.js';

export class TouchReplay {
  constructor(child, { signal, timeout = 10000 } = {}) {
    this.child = child;
    this.signal = signal;
    this.pending = [];
    this.messages = [];
    this.stderr = '';
    this.closed = false;
    this.lines = createInterface({ input: child.stdout, crlfDelay: Infinity });
    child.stderr.on('data', data => { this.stderr = (this.stderr + data).slice(-4000); });
    child.stdin.on('error', error => this.fail(error));
    this.lines.on('line', line => {
      const ready = /^STUDIO_REPLAY_READY (\d+)$/.exec(line);
      if (ready) { this.pid = Number(ready[1]); line = 'STUDIO_REPLAY_READY'; }
      if (!['STUDIO_REPLAY_READY', 'STUDIO_REPLAY_LOADED', 'STUDIO_REPLAY_DONE'].includes(line)) return this.fail(new Error(`Unexpected replay output: ${line.slice(0, 180)}`));
      const pending = this.pending.shift();
      if (pending) pending.resolve(line); else this.messages.push(line);
    });
    this.exited = new Promise(resolve => {
      child.once('error', error => { this.fail(error); resolve(); });
      child.once('close', code => {
        this.closed = true;
        this.fail(new Error(`Touch replay ended (${code}). ${this.stderr.trim()}`));
        resolve();
      });
    });
    this.aborted = () => {
      this.fail(signal.reason ?? new Error('Replay stopped'));
      child.stdin.end();
    };
    signal?.addEventListener('abort', this.aborted, { once: true });
    this.ready = this.expect('STUDIO_REPLAY_READY', timeout);
    if (signal?.aborted) this.aborted();
  }

  fail(error) {
    this.failure ??= error;
    for (const pending of this.pending.splice(0)) pending.reject(error);
  }

  async expect(expected, timeout) {
    let timer;
    let pending;
    try {
      if (this.failure) throw this.failure;
      const message = this.messages.length ? this.messages.shift() : await new Promise((resolve, reject) => {
        pending = { resolve, reject };
        this.pending.push(pending);
        timer = setTimeout(() => { this.fail(new Error('Touch replay response timed out.')); this.child.stdin.end(); }, timeout);
      });
      if (message !== expected) throw new Error(`Expected ${expected}, received ${message}`);
    } finally {
      clearTimeout(timer);
      if (pending) this.pending = this.pending.filter(item => item !== pending);
    }
  }

  async sendFrames(frames, prepare = false) {
    this.signal?.throwIfAborted();
    if (this.failure) throw this.failure;
    if (!frames.length) return;
    const first = frames[0].startMs;
    const events = frames.flatMap(frame => [
      ...frame.events.map(event => `${frame.startMs - first} ${event.type} ${event.code} ${event.value}\n`),
      `${frame.startMs - first} 0 0 0\n`,
    ]);
    const done = this.expect(prepare ? 'STUDIO_REPLAY_LOADED' : 'STUDIO_REPLAY_DONE', prepare ? 30000 : frames.at(-1).startMs - first + 15000);
    this.child.stdin.write(`${prepare ? 'P' : 'B'} ${events.length}\n${events.join('')}`);
    await done;
  }

  batch(frames) { return this.sendFrames(frames); }
  prepare(frames) { return this.sendFrames(frames, true); }

  async run(origin, duration) {
    this.signal?.throwIfAborted();
    if (this.failure) throw this.failure;
    const done = this.expect('STUDIO_REPLAY_DONE', duration + 30000);
    this.child.stdin.write(`R ${origin}\n`);
    await done;
  }

  async close() {
    this.signal?.removeEventListener('abort', this.aborted);
    if (!this.closed) this.child.stdin.end();
    const timer = setTimeout(() => this.child.kill(), 5000);
    try { await this.exited; } finally { clearTimeout(timer); this.lines.close(); }
  }
}

export function textReplayPlan(recording, values) {
  return (recording.textSteps ?? []).flatMap((step, group) => {
    if (step.type !== 'text') return [{ kind: step.type, atMs: step.startMs, group, ...(step.type === 'action' ? { action: step.action } : {}) }];
    const value = values.get(step.name);
    const operations = step.operations && value === step.text ? step.operations : [{ kind: 'edit', atMs: 0, text: value }];
    return operations.map(operation => ({ kind: operation.kind === 'edit' ? 'type' : 'delete',
      atMs: step.startMs + operation.atMs, group, ...(operation.kind === 'edit' ? { text: operation.text } : {}) }));
  }).sort((left, right) => left.atMs - right.atMs);
}

export async function replayNative(adb, recording, values, { signal, log = console.log, sleep = delay, clock = () => performance.now() } = {}) {
  const controller = new AbortController();
  const combined = signal ? AbortSignal.any([signal, controller.signal]) : controller.signal;
  let replay;
  let checking;
  let watcher;
  let textToken;
  try {
    replay = await adb.openReplay(recording.device, combined);
    await replay.ready;
    if (adb.replayBackend === 'framework') log('Replaying via Android input framework; root and raw-input write access are not required.');
    if (recording.initialState) {
      const state = recording.initialState;
      const events = state.slots.flatMap((slot, index) => [
        { type: 3, code: 0x2f, value: index }, { type: 3, code: 0x35, value: slot.x }, { type: 3, code: 0x36, value: slot.y },
      ]);
      events.push({ type: 3, code: 0x2f, value: state.slot });
      await replay.batch([{ startMs: 0, events }]);
    }
    watcher = setInterval(() => {
      if (checking) return;
      checking = (async () => {
        const display = await adb.display();
        for (const key of ['width', 'height', 'rotation']) {
          if (display[key] !== recording.device[key]) throw new Error('Screen size/rotation changed during playback.');
        }
      })().catch(error => controller.abort(error)).finally(() => { checking = undefined; });
    }, 1000);
    if (recording.textSteps?.length && replay.prepare) {
      const status = await requireKeyboard(adb);
      if (!status.timedReplay) throw new Error('Recorder keyboard needs timed playback support. Rebuild and repair the recorder keyboard.');
      if (!Number.isSafeInteger(replay.pid) || replay.pid < 2) throw new Error('Native replay did not identify its process.');
      const frames = recording.version === 3 ? recording.frames : recording.gestures.flatMap(gesture => gestureFrames(gesture, recording.device));
      if (frames.length) await replay.prepare(frames);
      textToken = randomUUID();
      const payloads = textPayloads(JSON.stringify(textReplayPlan(recording, values)));
      for (const [index, payload] of payloads.entries()) {
        combined.throwIfAborted();
        await keyboardCommand(adb, 'load-playback', { token: textToken, reset: index === 0 ? '1' : '0', payload }, { signal: combined });
      }
      const plan = await keyboardCommand(adb, 'arm-playback', { token: textToken, pid: String(replay.pid) }, { signal: combined });
      if (!Number.isSafeInteger(plan.startedAt) || plan.startedAt < 0) throw new Error('Invalid Android playback clock.');
      log('Replaying original input and timed keyboard actions on Android');
      const touches = frames.length ? replay.run(plan.startedAt + frames[0].startMs, frames.at(-1).startMs) : Promise.resolve();
      const typing = (async () => {
        while (true) {
          combined.throwIfAborted();
          const current = await keyboardCommand(adb, 'playback-status', { token: textToken }, { signal: combined });
          if (current.state === 'complete') return;
          if (current.state !== 'playing') throw new Error(current.error || 'Scheduled keyboard playback stopped.');
          await sleep(250, undefined, { signal: combined });
        }
      })();
      try { await Promise.all([touches, typing]); }
      catch (error) { controller.abort(error); await Promise.allSettled([touches, typing]); throw error; }
      combined.throwIfAborted();
      return;
    }
    const steps = playbackSteps(recording);
    const origin = clock();
    const wait = async atMs => {
      combined.throwIfAborted();
      const remaining = origin + atMs - clock();
      if (remaining > 0) await sleep(remaining, undefined, { signal: combined });
      combined.throwIfAborted();
    };
    for (let index = 0; index < steps.length;) {
      const step = steps[index];
      if (!['gesture', 'frame'].includes(step.type)) await requireKeyboard(adb);
      await wait(step.startMs);
      if (step.type === 'gesture' || step.type === 'frame') {
        const frames = [];
        while (index < steps.length && ['gesture', 'frame'].includes(steps[index].type)) {
          const current = steps[index++];
          frames.push(...(current.type === 'frame' ? [current] : gestureFrames(current, recording.device)));
        }
        log(`Replaying recorded input: ${frames.length} frames`);
        await replay.batch(frames);
      } else {
        log(`Replaying ${step.type}${step.name ? ` (${step.name})` : ''}`);
        if (step.type === 'text') {
          const value = values.get(step.name);
          const operations = step.operations && value === step.text ? step.operations : [{ kind: 'edit', atMs: 0, text: value }];
          for (const operation of operations) {
            await wait(step.startMs + operation.atMs);
            if (operation.kind === 'delete') await keyboardCommand(adb, 'delete', {}, { signal: combined });
            else for (const payload of textPayloads(operation.text)) {
              combined.throwIfAborted();
              await keyboardCommand(adb, 'type', { payload }, { signal: combined });
            }
          }
        } else await keyboardCommand(adb, step.type, step.type === 'action' ? { action: String(step.action) } : {}, { signal: combined });
        await wait(step.startMs + step.durationMs);
        index += 1;
      }
    }
    combined.throwIfAborted();
  } finally {
    clearInterval(watcher);
    await replay?.close();
    if (textToken) await keyboardCommand(adb, 'cancel-playback', { token: textToken }, { signal: undefined, timeout: 5000 }).catch(() => {});
    await checking;
    combined.throwIfAborted();
  }
}
