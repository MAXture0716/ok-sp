import { h } from '../core/dom.js';
import { forget, now, onRender, render, today as day } from '../core/store.js';
import { dayAndTime } from '../logic/time.js';
import { reasonLines, shortName, stepRows, topView } from '../logic/view.js';
import { drawPicture } from '../parts/pictures.js';
import { big, note, plate, row, title } from '../parts/ui.js';

function steps(list) {
  const rows = stepRows(list), over = rows.filter(one => one.state === 'done' || one.state === 'skip').length;
  return rows.length ? h('section', { key: 'steps' }, title(`${over} / ${rows.length} 项`), plate(rows.map(one => row({ key: one.key, icon: one.icon, on: one.state === 'now', name: one.name, line: one.text, tone: one.tone, end: one.time })))) : null;
}
const info = run => run.info.length ? h('section', { key: 'info' }, title('进度'), h('div', { class: 'plate padded' }, h('dl', {}, run.info.map(([name, value]) => [h('dt', { key: name }, name), h('dd', { key: `${name} value` }, value)])))) : null;
const said = run => run.lines.length ? h('section', { key: 'said' }, title('刚才在做'), plate(h('div', { class: 'log' }, run.lines.map(line => h('p', { key: `${line.at} ${line.text}` }, h('time', {}, line.at), h('span', { 'data-tone': line.tone }, line.text)))))) : null;
const last = one => h('section', { key: 'last' }, title(`上一次：${shortName(one.name)}`, dayAndTime(one.endedAt, day())), h('div', { class: 'plate padded say-lines' }, reasonLines(one.text).map((line, i) => h('p', { key: String(i) }, line))));

let leaving = false, problem = null; // Why it is still paired although somebody wanted to end that.
async function leave() {
  if (!confirm('取消配对？这个浏览器以后要再用，需要重新填配对码。')) return;
  leaving = true; render();
  problem = await forget();
  leaving = false; render();
}
onRender(({ status }) => { if (status === 'new') problem = null; });

export function today(snapshot) {
  const view = topView(snapshot, now()), { run, queue, pc } = snapshot;
  return h('div', { class: 'cols' },
    h('div', { class: 'col' },
      h('section', { class: `hero ${view.mode}`, key: 'hero' }, h('h1', {}, view.title), view.text ? h('p', {}, view.text) : null),
      pc.locked && view.mode === 'idle' ? note('电脑锁屏或者断开了远程桌面。', 'warm') : null,
      view.mode === 'idle' && snapshot.last ? last(snapshot.last) : null,
      drawPicture(snapshot),
      (run || snapshot.launching) && queue.length ? note(`后面还有：${queue.map(shortName).join('、')}`) : null),
    h('div', { class: 'col' },
      run ? [steps(run.steps), info(run), said(run)] : view.mode === 'idle' && snapshot.last ? steps(snapshot.last.steps) : null,
      h('section', { class: 'end', key: 'end' }, note('现在只能看。开始、停止和改设置，请在电脑上做。'), problem ? note(`电脑还没有确认取消，连上以后可以再试。${problem}`, 'bad') : null, big(leaving ? '正在取消…' : '取消配对', leave, { kind: 'plain', disabled: leaving }))));
}
