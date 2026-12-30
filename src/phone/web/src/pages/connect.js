import { h } from '../core/dom.js';
import { connect, enter, render } from '../core/store.js';
import { cleanCode } from '../logic/view.js';
import { big, note } from '../parts/ui.js';

let typed = '', problem = null, busy = false;
async function go() {
  const code = cleanCode(typed);
  problem = code.length === 6 ? null : '配对码是 6 位数字，在 ok-sp 的「手机远程」里。';
  if (!problem) {
    busy = true; render();
    problem = await enter(code);
    busy = false;
    if (!problem) typed = '';
  }
  render();
}

/** What there is to see while nothing has come from the PC. */
export function connectPage({ status, reason }) {
  if (status === 'connecting') return h('section', { class: 'hero' }, h('h1', {}, '正在连接电脑'), h('p', {}, '几秒就好。'));
  if (status === 'offline') return h('section', { class: 'hero' }, h('h1', {}, '连不上电脑'), h('p', {}, reason), big('重新连接', connect));
  return h('section', { class: 'hero' }, h('h1', {}, '连接电脑'), h('p', {}, '在电脑上打开 ok-sp，点左侧的「手机远程」，再点「显示配对码」。'),
    h('form', { class: 'form', onsubmit: event => { event.preventDefault(); void go(); } },
      h('input', { class: 'type', type: 'text', inputMode: 'numeric', placeholder: '6 位配对码', 'aria-label': '配对码', autocomplete: 'off', maxLength: 12, value: typed, oninput: event => { typed = event.target.value; } }),
      problem || reason ? h('p', { class: 'note bad', role: 'alert' }, problem ?? reason) : null, big(busy ? '正在连接…' : '连接', () => void go(), { disabled: busy })));
}
