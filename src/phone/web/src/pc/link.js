// The PC that serves this page. The key stays in this browser and goes into a header of every request, so no other page can use it.
const KEPT = 'oksp-paired', DEVICE = 'oksp-device';
const NEWS_MS = 40000, LOOK_MS = 15000, RETRY_MS = 4000, QUICK_MS = 300;
const SILENT = '电脑没有回答。请确认它开着，Tailscale 和 ok-sp 都在运行，ok-sp 的「手机远程」是打开的。';

let paired = null; // For a browser that keeps nothing.
function read(name, unavailable = null) {
  let raw;
  try { raw = localStorage.getItem(name); } catch { return unavailable; }
  // A readable empty or malformed entry must not restore a pairing from this tab.
  try { return JSON.parse(raw); } catch { return null; }
}
const write = (name, value) => { try { value === null ? localStorage.removeItem(name) : localStorage.setItem(name, JSON.stringify(value)); } catch { /* It lasts until the page is closed. */ } };
export function current() {
  paired = read(KEPT, paired);
  return paired;
}
const keep = value => { paired = value; write(KEPT, value); };

export function onPairingChange(refresh) {
  addEventListener('storage', event => {
    if (event.key !== KEPT && event.key !== null) return;
    paired = null;
    refresh();
  });
}

/** What the PC lists this browser as. */
function browserName(agent = navigator.userAgent) {
  const system = /iPhone/.test(agent) ? 'iPhone' : /iPad/.test(agent) ? 'iPad' : /Android/.test(agent) ? 'Android' : /Windows/.test(agent) ? 'Windows' : /Mac OS/.test(agent) ? 'Mac' : 'Linux';
  const browser = /Edg/.test(agent) ? 'Edge' : /Firefox|FxiOS/.test(agent) ? 'Firefox' : /Chrome|CriOS/.test(agent) ? 'Chrome' : 'Safari';
  return `${browser} · ${system}`;
}

/** So that pairing again replaces the old entry on the PC. */
function device() {
  let own = read(DEVICE);
  if (!own) write(DEVICE, own = [...crypto.getRandomValues(new Uint8Array(12))].map(n => n.toString(16).padStart(2, '0')).join(''));
  return own;
}

/** Always answers { ok, error, ... }; never throws. */
async function call(method, path, body, patience) {
  const stop = new AbortController(), timer = setTimeout(() => stop.abort(), patience), key = current()?.key;
  try {
    const response = await fetch(path, {
      method, cache: 'no-store', signal: stop.signal, body: body && JSON.stringify(body),
      headers: { ...(body && { 'Content-Type': 'application/json' }), ...(key && { Authorization: `Bearer ${key}` }) }
    });
    return await response.json();
  } catch { return { ok: false, error: SILENT }; } finally { clearTimeout(timer); }
}

export async function pair(code) {
  const reply = await call('POST', '/v1/pair', { code, name: browserName(), device: device() }, LOOK_MS);
  if (reply.ok) keep({ key: reply.key, name: reply.name });
  return reply;
}
/** The key is kept until the PC has let go of it. Otherwise it would go on listing this browser. A pairing that another tab has made meanwhile stays. */
export async function leave() {
  const key = current()?.key, reply = await call('POST', '/v1/leave', {}, LOOK_MS);
  if ((reply.ok || reply.forgotten) && current()?.key === key) keep(null);
  return reply;
}
/** null: this browser has been paired again since, so the picture is not for the pairing it has now. */
export async function picture() {
  const key = current()?.key, reply = await call('GET', '/v1/picture', null, LOOK_MS);
  return current()?.key === key ? reply : null;
}

const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

/** Asks for the next state again and again. The PC answers when something changes, or after 25 seconds. Answers how to stop it.
 *  It is about one pairing. When another tab has paired this browser again, nothing more is told, and again() starts over. */
export function follow(tell, again) {
  const key = current()?.key;
  let mine = true, after = '', misses = 0;
  void (async () => {
    while (mine) {
      const reply = await call('GET', `/v1/state?after=${encodeURIComponent(after)}`, null, NEWS_MS);
      if (!mine) return;
      if (current()?.key !== key) { again(); return; }
      if (reply.ok) {
        misses = 0;
        after = reply.rev;
        tell({ status: 'online', ...(reply.snapshot && { snapshot: reply.snapshot }), reason: null });
        continue;
      }
      if (reply.forgotten) { keep(null); tell({ status: 'new', snapshot: null, reason: reply.error }); return; }
      after = '';
      // One miss is normal when a phone changes from Wi-Fi to mobile data.
      const first = ++misses === 1;
      if (!first) tell({ status: 'offline', reason: reply.error ?? SILENT });
      await pause(first ? QUICK_MS : RETRY_MS);
    }
  })();
  return () => { mine = false; };
}
