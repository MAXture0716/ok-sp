// Pages are written as functions of the state: h() describes what should be there, paint() changes only what differs. Nodes stay
// where they are, because replacing a button between finger down and finger up would swallow the tap. Words from the PC only ever
// become text nodes, never HTML.
import { ICONS } from './icons.js';

export const $ = id => document.getElementById(id);
const real = kids => kids.flat(Infinity).filter(kid => kid !== null && kid !== undefined && kid !== false && kid !== true && kid !== '');
export const h = (tag, props, ...kids) => ({ tag, props: props ?? {}, kids: real(kids).map(kid => typeof kid === 'object' ? kid : String(kid)) });
export const icon = name => h('span', { class: 'glyph', glyph: ICONS[name] ? name : 'dots', 'aria-hidden': 'true' });

const known = new WeakMap(); // node -> what it was painted from
const AS_PROPERTY = new Set(['disabled', 'hidden', 'src', 'type', 'placeholder', 'inputMode', 'rows', 'maxLength', 'tabIndex']);

function set(node, name, value) {
  if (name === 'key' || name === 'style') return;
  if (name === 'class') node.className = value ?? '';
  else if (name === 'glyph') node.innerHTML = `<svg viewBox="0 0 24 24" fill="currentColor">${ICONS[value]}</svg>`; // Only ever our own drawings.
  else if (name === 'value') { if (document.activeElement !== node && node.value !== String(value ?? '')) node.value = value ?? ''; }
  else if (name.startsWith('on') || AS_PROPERTY.has(name)) node[name] = value ?? (name.startsWith('on') ? null : name === 'src' || name === 'placeholder' ? '' : false);
  else if (value === null || value === undefined || value === false) node.removeAttribute(name);
  else node.setAttribute(name, value === true ? '' : value);
}

function update(node, now) {
  const before = known.get(node);
  known.set(node, now);
  for (const name in before.props) if (!(name in now.props)) set(node, name, undefined);
  for (const name in now.props) if (name === 'value' || before.props[name] !== now.props[name]) set(node, name, now.props[name]);
  for (const [name, value] of Object.entries(now.props.style ?? {})) if (before.props.style?.[name] !== value) node.style.setProperty(name, value);
  if (!now.props.glyph) paint(node, now.kids);
  return node;
}

function create(now) {
  if (typeof now === 'string') return document.createTextNode(now);
  const node = document.createElement(now.tag);
  known.set(node, { props: {} });
  return update(node, now);
}

/** Makes the children of `parent` what `kids` say. */
export function paint(parent, kids) {
  const old = [...parent.childNodes], byKey = new Map(), plain = [];
  for (const node of old) { const key = known.get(node)?.props.key; key === undefined ? plain.push(node) : byKey.set(String(key), node); }
  const wanted = real([kids]).map(kid => {
    if (typeof kid !== 'object') {
      const node = plain[0]?.nodeType === 3 ? plain.shift() : null;
      if (!node) return document.createTextNode(kid);
      if (node.data !== String(kid)) node.data = kid;
      return node;
    }
    const fits = node => node?.nodeType === 1 && node.localName === kid.tag;
    if (kid.props.key !== undefined) { const node = byKey.get(String(kid.props.key)); if (fits(node)) { byKey.delete(String(kid.props.key)); return update(node, kid); } return create(kid); }
    const at = plain.findIndex(fits);
    return at < 0 ? create(kid) : update(plain.splice(0, at + 1)[at], kid);
  });
  const stays = new Set(wanted);
  for (const node of old) if (!stays.has(node)) node.remove();
  wanted.forEach((node, i) => { if (parent.childNodes[i] !== node) parent.insertBefore(node, parent.childNodes[i] ?? null); });
}
