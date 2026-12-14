import { validateTextSteps } from './text.js';
import { validateFrames } from './raw.js';

export function parseEvent(line) {
  const match = line.match(/^\[\s*(\d+(?:\.\d+)?)\]\s+(?:\/dev\/input\/event\d+:\s+)?([\da-f]{4})\s+([\da-f]{4})\s+([\da-f]{8})\s*$/i);
  if (!match) return null;
  return { timeMs: Number(match[1]) * 1000, type: parseInt(match[2], 16), code: parseInt(match[3], 16), value: parseInt(match[4], 16) };
}

export function toScreen(rawX, rawY, context) {
  const { touch, width, height, rotation } = context;
  if (rawX < touch.x.min || rawX > touch.x.max || rawY < touch.y.min || rawY > touch.y.max) {
    throw new Error('Touch coordinate outside advertised range.');
  }
  const horizontal = (rawX - touch.x.min) / (touch.x.max - touch.x.min);
  const vertical = (rawY - touch.y.min) / (touch.y.max - touch.y.min);
  const transforms = [
    [horizontal, vertical], [vertical, 1 - horizontal],
    [1 - horizontal, 1 - vertical], [1 - vertical, horizontal],
  ];
  const [x, y] = transforms[rotation];
  return { x: Math.round(x * (width - 1)), y: Math.round(y * (height - 1)) };
}

export class TouchDecoder {
  constructor(context) {
    this.context = context;
    this.slots = new Map();
    this.slot = 0;
    this.gestures = [];
    this.current = null;
    this.origin = null;
    this.firstTime = null;
    this.lastTime = null;
    this.pointCount = 0;
  }

  initialize(state) {
    if (this.lastTime !== null || this.slots.size || !state || state.version !== 1 ||
        !Array.isArray(state.slots) || state.slots.length < 1 || state.slots.length > 32 ||
        !Number.isInteger(state.slot) || state.slot < 0 || state.slot >= state.slots.length) {
      throw new Error('Invalid initial touch state.');
    }
    for (const [index, slot] of state.slots.entries()) {
      if (!slot || !Number.isSafeInteger(slot.x) || !Number.isSafeInteger(slot.y)) throw new Error('Invalid initial touch coordinates.');
      toScreen(slot.x, slot.y, this.context);
      this.slots.set(index, { active: false, x: slot.x, y: slot.y });
    }
    this.slot = state.slot;
    if (state.timeMs !== undefined) {
      if (!Number.isFinite(state.timeMs) || state.timeMs < 0) throw new Error('Invalid capture clock.');
      this.origin = state.timeMs;
    }
  }

  feed(event) {
    if (this.lastTime !== null && event.timeMs < this.lastTime) throw new Error('Touch timestamps moved backwards.');
    this.firstTime ??= event.timeMs;
    this.lastTime = event.timeMs;
    if (event.type === 0 && event.code === 3) throw new Error('Touch events dropped (SYN_DROPPED). Record again.');
    if (event.type === 3) {
      if (event.code === 0x2f) {
        if (event.value > 31) throw new Error('Invalid multitouch slot.');
        this.slot = event.value;
      }
      const slot = this.slots.get(this.slot) ?? { active: false };
      if (event.code === 0x39) {
        const down = event.value !== 0xffffffff;
        if (down && slot.active) throw new Error('Touch tracking restarted without release.');
        if (down && slot.released) throw new Error('Touch restarted before release frame.');
        if (!down && slot.pendingStart) throw new Error('Touch ended before its first frame.');
        slot.active = down;
        slot.pendingStart = down;
        slot.released = !down;
      }
      if (event.code === 0x35) slot.x = event.value;
      if (event.code === 0x36) slot.y = event.value;
      this.slots.set(this.slot, slot);
      if ([...this.slots.values()].filter(item => item.active).length > 1) {
        throw new Error('Multitouch is not supported. Record with one finger only.');
      }
    }
    if (event.type === 0 && event.code === 0) this.frame(event.timeMs);
  }

  frame(timeMs) {
    const active = [...this.slots.entries()].find(([, slot]) => slot.active);
    if (active) {
      const [slotId, slot] = active;
      if (slot.x === undefined || slot.y === undefined) throw new Error('Missing initial touch coordinates. Lift finger and record again.');
      if (this.current && this.current.slotId !== slotId) throw new Error('Finger slot changed during gesture.');
      if (!this.current) {
        this.origin ??= timeMs;
        this.current = { slotId, startTime: timeMs, startMs: Math.round(timeMs - this.origin), points: [] };
      }
      this.point(slot, timeMs);
      slot.pendingStart = false;
    } else if (this.current) {
      this.point(this.slots.get(this.current.slotId), timeMs, true);
      const { startMs, points, startTime } = this.current;
      this.gestures.push({ startMs, durationMs: Math.round(timeMs - startTime), points });
      this.current = null;
    }
    for (const slot of this.slots.values()) slot.released = false;
  }

  point(slot, timeMs, release = false) {
    const { x, y } = toScreen(slot.x, slot.y, this.context);
    const last = this.current.points.at(-1);
    const atMs = Math.round(timeMs - this.current.startTime);
    if (atMs > 300000) throw new Error('Single gesture exceeds five-minute limit.');
    if (!last || last.x !== x || last.y !== y || (release && last.atMs !== atMs)) {
      if (this.current.points.length >= 20000 || this.pointCount >= 200000) throw new Error('Touch path point limit reached.');
      this.current.points.push({ atMs, x, y });
      this.pointCount += 1;
    }
  }

  get incomplete() {
    return this.current !== null || [...this.slots.values()].some(slot => slot.active);
  }
}

export function classify(gesture) {
  const first = gesture.points[0];
  const last = gesture.points.at(-1);
  if (gesture.points.every(point => Math.hypot(point.x - first.x, point.y - first.y) <= 4)) {
    return gesture.durationMs < 300 ? 'tap' : 'hold';
  }
  const horizontal = last.x - first.x;
  const vertical = last.y - first.y;
  const lengthSquared = horizontal ** 2 + vertical ** 2;
  if (lengthSquared < 1) return 'path';
  let previous = 0;
  for (const point of gesture.points) {
    const progress = ((point.x - first.x) * horizontal + (point.y - first.y) * vertical) / lengthSquared;
    const distance = Math.abs((point.x - first.x) * vertical - (point.y - first.y) * horizontal) / Math.sqrt(lengthSquared);
    if (distance > 4 || progress < previous - 0.01 || progress < -0.01 || progress > 1.01) return 'path';
    previous = Math.max(previous, progress);
  }
  return 'swipe';
}

export function validateRecording(recording) {
  if (!recording || ![1, 2, 3].includes(recording.version) || recording.complete !== true) throw new Error('Recording is incomplete or has unsupported version.');
  const device = recording.device;
  const integer = (value, min, max) => Number.isSafeInteger(value) && value >= min && value <= max;
  if (!device || typeof device.serial !== 'string' || !device.serial ||
      !integer(device.width, 1, 32768) || !integer(device.height, 1, 32768) || !integer(device.rotation, 0, 3) ||
      !/^\/dev\/input\/event\d+$/.test(device.touch?.path) || typeof device.touch.name !== 'string') {
    throw new Error('Invalid recording device metadata.');
  }
  for (const axis of ['x', 'y']) {
    const range = device.touch[axis];
    if (!range || !Number.isSafeInteger(range.min) || !Number.isSafeInteger(range.max) || range.min >= range.max) {
      throw new Error('Invalid touchscreen axis range.');
    }
  }
  if (!Array.isArray(recording.gestures) || (recording.version === 1 && !recording.gestures.length) || recording.gestures.length > 10000) {
    throw new Error('Recording must contain 1-10000 completed gestures.');
  }
  let previousEnd = 0;
  let pointCount = 0;
  for (const gesture of recording.gestures) {
    if (!integer(gesture.startMs, previousEnd, 86400000) || !integer(gesture.durationMs, 0, 300000) ||
        !Array.isArray(gesture.points) || gesture.points.length < 1 || gesture.points.length > 20000) {
      throw new Error('Invalid gesture timing or point count.');
    }
    let previousTime = 0;
    for (const point of gesture.points) {
      if (!integer(point.atMs, previousTime, gesture.durationMs) ||
          !integer(point.x, 0, device.width - 1) || !integer(point.y, 0, device.height - 1)) {
        throw new Error('Invalid point coordinates/timing.');
      }
      previousTime = point.atMs;
    }
    if (gesture.points[0].atMs !== 0 || gesture.points.at(-1).atMs !== gesture.durationMs) {
      throw new Error('Gesture must include its start and release timestamps.');
    }
    pointCount += gesture.points.length;
    previousEnd = gesture.startMs + gesture.durationMs;
  }
  if (pointCount > 200000 || previousEnd > 86400000) throw new Error('Recording is too large.');
  validateFrames(recording);
  validateTextSteps(recording);
  return recording;
}


