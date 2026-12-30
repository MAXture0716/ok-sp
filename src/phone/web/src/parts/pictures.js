// The game's picture: asked for again and again during a run, and once when somebody asks. It is only looked at, never tapped into the game.
import { h } from '../core/dom.js';
import { now, onRender, render, state } from '../core/store.js';
import { takenAt } from '../logic/time.js';
import { isPicture, isRunning } from '../logic/view.js';
import { picture } from '../pc/link.js';
import { big, note } from './ui.js';

const PACE = 3000;
const latest = { src: null, at: null, error: null }; // The last picture, and why there is no newer one.
let looking = false, asked = false, turn = 0; // turn: goes on when what was asked for before no longer counts.

const wanted = () => state.status === 'online' && !document.hidden && state.snapshot?.game === 'open' && isRunning(state.snapshot);
async function take() {
  const mine = turn, reply = await picture();
  if (mine !== turn || !reply) return;
  if (reply.ok && isPicture(reply.image)) Object.assign(latest, { src: reply.image, at: reply.at, error: null });
  else latest.error = reply.error ?? '画面没能取到。';
}
/** The next one is asked for after the last has come, so a slow line is never crowded. */
async function look() {
  if (looking) return;
  looking = true;
  try {
    while (wanted()) {
      const began = Date.now();
      await take();
      render();
      await new Promise(done => setTimeout(done, Math.max(200, PACE - (Date.now() - began))));
    }
  } finally { looking = false; }
}
async function once() { asked = true; render(); await take(); asked = false; render(); }

onRender(({ snapshot }) => {
  if (snapshot?.game !== 'open') { turn++; Object.assign(latest, { src: null, at: null, error: null }); }
  if (wanted()) void look();
});

export function drawPicture(snapshot) {
  if (snapshot.game !== 'open') return null;
  const live = isRunning(snapshot), frame = live || latest.src ? h('div', { class: 'picture' }, latest.src ? h('img', { src: latest.src, alt: '游戏画面' }) : h('span', { class: 'wait' }, latest.error ?? '正在取画面…'), latest.src ? h('time', {}, takenAt(latest.at, live ? now() : 0)) : null) : null;
  return h('section', { key: 'picture' }, frame, latest.error && (latest.src || !live) ? note(latest.error, 'bad') : null, live ? null : big(latest.src ? '再取一张' : '看画面', () => void once(), { kind: 'soft', disabled: asked }));
}
