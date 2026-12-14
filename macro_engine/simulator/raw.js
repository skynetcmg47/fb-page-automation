export function rawFrame(event) {
  if ([1, 2, 3].includes(event.type)) return { type: event.type, code: event.code, value: event.value | 0 };
  return null;
}

export function validateFrames(recording) {
  if (recording.version !== 3) {
    if (recording.frames !== undefined || recording.initialState !== undefined) throw new Error('Raw frames require recording version 3.');
    return;
  }
  const state = recording.initialState;
  if (!state || state.version !== 1 || !Array.isArray(state.slots) || state.slots.length < 1 || state.slots.length > 32 ||
      !Number.isInteger(state.slot) || state.slot < 0 || state.slot >= state.slots.length) throw new Error('Invalid raw initial state.');
  for (const slot of state.slots) {
    for (const axis of ['x', 'y']) {
      if (!Number.isSafeInteger(slot?.[axis]) || slot[axis] < recording.device.touch[axis].min || slot[axis] > recording.device.touch[axis].max) throw new Error('Invalid raw initial coordinates.');
    }
  }
  if (!Array.isArray(recording.frames) || recording.frames.length > 100000) throw new Error('Invalid raw input frames.');
  let previous = 0;
  let count = 0;
  const slots = new Set();
  const keys = new Set();
  let selected = state.slot;
  for (const frame of recording.frames) {
    if (!Number.isSafeInteger(frame.startMs) || frame.startMs < previous || frame.startMs > 86400000 ||
        !Array.isArray(frame.events) || !frame.events.length || frame.events.length > 256) throw new Error('Invalid raw frame timing or size.');
    previous = frame.startMs;
    for (const event of frame.events) {
      if (!event || !Number.isInteger(event.type) || !Number.isInteger(event.code) || !Number.isInteger(event.value) ||
          event.value < -2147483648 || event.value > 2147483647) throw new Error('Invalid raw event.');
      if (event.type === 1 && event.code > 0 && event.code <= 767 && event.value >= 0 && event.value <= 2) {
        if (event.value === 0) keys.delete(event.code); else keys.add(event.code);
      } else if (event.type === 2 && [6, 8].includes(event.code)) {
      } else if (event.type === 3 && event.code >= 0x2f && event.code <= 0x3d) {
        if (event.code === 0x2f) {
          if (event.value < 0 || event.value >= state.slots.length) throw new Error('Invalid raw slot.');
          selected = event.value;
        } else if (event.code === 0x39) {
          if (event.value === -1) slots.delete(selected);
          else if (event.value >= 0 && !slots.has(selected) && slots.size === 0) slots.add(selected);
          else throw new Error('Invalid raw tracking ID.');
        } else if ([0x35, 0x36].includes(event.code)) {
          const axis = recording.device.touch[event.code === 0x35 ? 'x' : 'y'];
          if (event.value < axis.min || event.value > axis.max) throw new Error('Raw coordinate outside touchscreen range.');
        }
      } else throw new Error('Unsupported raw event.');
      count += 1;
    }
  }
  if (count > 200000) throw new Error('Raw event limit reached.');
  if (slots.size || keys.size) throw new Error('Raw recording ends with active touches or keys.');
}

export function gestureFrames(gesture, context) {
  const { touch, width, height, rotation } = context;
  const eventsAt = point => {
    const x = width === 1 ? 0 : point.x / (width - 1);
    const y = height === 1 ? 0 : point.y / (height - 1);
    const [horizontal, vertical] = [[x, y], [1 - y, x], [1 - x, 1 - y], [y, 1 - x]][rotation];
    return [
      { type: 3, code: 0x35, value: Math.round(touch.x.min + horizontal * (touch.x.max - touch.x.min)) },
      { type: 3, code: 0x36, value: Math.round(touch.y.min + vertical * (touch.y.max - touch.y.min)) },
    ];
  };
  const frames = gesture.points.map(point => ({ startMs: gesture.startMs + point.atMs, events: eventsAt(point) }));
  frames[0].events.unshift({ type: 3, code: 0x2f, value: 0 }, { type: 3, code: 0x39, value: 1 }, { type: 1, code: 330, value: 1 });
  frames.push({ startMs: gesture.startMs + gesture.durationMs, events: [
    { type: 3, code: 0x39, value: -1 }, { type: 1, code: 330, value: 0 },
  ] });
  return frames;
}
