import { $, h, paint } from './core/dom.js';
import { connect, now, onRender, render, state } from './core/store.js';
import { clockTime } from './logic/time.js';
import { isRunning, topView } from './logic/view.js';
import { connectPage } from './pages/connect.js';
import { today } from './pages/today.js';

onRender(({ status, snapshot }) => {
  document.documentElement.dataset.link = status;
  const said = { online: snapshot?.pc.name, connecting: '正在连接', offline: '连不上', new: '未连接' }[status];
  paint($('app'), [
    h('header', { key: 'top' }, h('strong', {}, '白银之城'), h('span', { class: 'pill' }, h('i', { class: 'dot' }), h('span', {}, said))),
    h('main', { key: 'main' }, status !== 'online' && snapshot ? h('p', { class: 'stale', role: 'status', key: 'stale' }, `连不上电脑。下面是 ${clockTime(snapshot.time)} 时的样子。`) : null,
      snapshot ? today(snapshot) : connectPage(state))
  ]);
  // What the browser shows on its tab, for whoever is looking at another one.
  const view = snapshot && status === 'online' ? topView(snapshot, now()) : null;
  const title = !view || view.mode === 'idle' ? 'OK-SP' : `${view.mode === 'need' ? '要你帮忙：' : ''}${view.title}`;
  if (document.title !== title) document.title = title;
});

setInterval(() => { if (!document.hidden && isRunning(state.snapshot)) render(); }, 1000); // Clocks.
document.addEventListener('visibilitychange', () => { if (!document.hidden) state.status === 'offline' ? connect() : render(); });
connect();
document.documentElement.classList.remove('starting');
