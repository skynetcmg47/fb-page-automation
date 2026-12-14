export const context = {
  serial: 'TEST_PHONE',
  width: 101,
  height: 201,
  rotation: 0,
  touch: { path: '/dev/input/event0', name: 'test touchscreen', x: { min: 0, max: 1000 }, y: { min: 0, max: 1000 }, direct: true },
};

export function event(timeMs, type, code, value) {
  return { timeMs, type, code, value };
}

export function touchEvents({ start = 1000, duration = 100, x = 100, y = 200 } = {}) {
  return [
    event(start, 3, 0x39, 7), event(start, 3, 0x35, x), event(start, 3, 0x36, y), event(start, 0, 0, 0),
    event(start + duration, 3, 0x39, 0xffffffff), event(start + duration, 0, 0, 0),
  ];
}

export function rawLines(events) {
  return events.map(item => `[ ${(item.timeMs / 1000).toFixed(6)}] ${item.type.toString(16).padStart(4, '0')} ${item.code.toString(16).padStart(4, '0')} ${item.value.toString(16).padStart(8, '0')}\n`).join('');
}

export function recording(gestures = [{ startMs: 0, durationMs: 100, points: [{ atMs: 0, x: 10, y: 40 }, { atMs: 100, x: 10, y: 40 }] }]) {
  return { version: 1, complete: true, device: structuredClone(context), gestures };
}

