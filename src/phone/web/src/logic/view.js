// Turns what the PC says into the words on the screen. Nothing here touches the page, so all of it can be tested alone.
import { elapsed, lasting } from './time.js';

/** ok-sp puts notes in brackets behind some names. */
export const shortName = name => name.split('（')[0].trim();
export const isPicture = text => typeof text === 'string' && text.startsWith('data:image/jpeg;base64,');
export const isRunning = snapshot => !!snapshot && (!!snapshot.run || snapshot.launching || snapshot.queue.length > 0);
/** What people really type: full-width digits, a space in the middle. */
export const cleanCode = typed => typed.normalize('NFKC').replace(/\D/g, '');

const STEP = { now: ['live', 'play'], done: ['good', 'tick'], fail: ['bad', 'bang'], skip: ['', 'fast'], wait: ['', 'clock'] };
export const stepRows = steps => steps.map(one => {
  const [tone, icon] = STEP[one.state] ?? ['', 'dots'];
  return { key: one.name, name: one.name, state: one.state, tone, icon, text: one.text || { wait: '等待', now: '正在进行' }[one.state] || '', time: one.seconds > 0 ? lasting(one.seconds) : '' };
});

/** The top of the page. mode: need, live, paused, starting, idle. */
export function topView({ run, queue, game, needs, launching, launch }, now) {
  if (needs) return { mode: 'need', title: needs.title, text: needs.text };
  if (run) {
    const time = elapsed(run.startedAt, now), rows = stepRows(run.steps), at = rows.findIndex(one => one.state === 'now');
    if (run.paused) return { mode: 'paused', title: `${shortName(run.name)}暂停了`, text: time };
    if (at >= 0) return { mode: 'live', title: rows[at].name, text: `第 ${at + 1} 项，共 ${rows.length} 项 · ${time}` };
    return { mode: 'live', title: `正在运行${shortName(run.name)}`, text: [time, run.lines.at(-1)?.text].filter(Boolean).join(' · ') };
  }
  if (launching) return { mode: 'starting', title: game === 'open' ? '正在进入游戏' : '正在打开白银之城', text: launch ?? '第一次打开可能要一两分钟。' };
  if (queue.length) return { mode: 'starting', title: `${shortName(queue[0])}在排队`, text: '' };
  return { mode: 'idle', title: '没有任务在运行', text: game === 'open' ? '游戏开着。' : '游戏没有打开。' };
}

/** ok-sp writes its conclusion in one line: where it stopped ｜ why ｜ what to do. */
export const reasonLines = text => text.split('｜').map(part => part.trim()).filter(Boolean);
