import { current, follow, leave, onPairingChange, pair } from '../pc/link.js';
import { clockOffset } from '../logic/time.js';

/** status: new (not paired), connecting, online, offline. offset: how far the clock of this device is behind the PC's, in ms. */
export const state = { status: 'new', snapshot: null, reason: null, offset: 0 };

const painters = [];
export const onRender = paint => { painters.push(paint); };
export const render = () => { for (const paint of painters) paint(state); };
export const now = () => Date.now() + state.offset;
/** The PC's day, whatever the clock of this device says. */
export const today = () => (state.snapshot?.time ?? new Date().toISOString()).slice(0, 10);

let stop = () => {}, shown; // shown: the key of the pairing that the snapshot came with.
onPairingChange(connect);
export function connect() {
  stop();
  const key = current()?.key;
  if (key !== shown) { shown = key; state.snapshot = null; } // What another pairing showed does not stay.
  if (!key) { Object.assign(state, { status: 'new', snapshot: null, reason: null }); render(); return; }
  Object.assign(state, { status: 'connecting', reason: null });
  render();
  stop = follow(news => {
    Object.assign(state, news);
    if (news.snapshot) state.offset = clockOffset(news.snapshot.time, Date.now());
    render();
  }, connect);
}

/** Answers what stood in the way, or null. */
export async function enter(code) {
  const reply = await pair(code);
  if (!reply.ok) return reply.error ?? '电脑没有回答。';
  connect();
  return null;
}
/** Answers what stood in the way, or null. Then this browser is still paired, and it can be tried again. */
export async function forget() {
  stop();
  const reply = await leave();
  connect();
  return reply.ok || reply.forgotten ? null : reply.error ?? '电脑没有回答。';
}
