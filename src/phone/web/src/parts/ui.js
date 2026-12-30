// The few shapes everything is made of.
import { h, icon } from '../core/dom.js';

export const plate = (...rows) => h('div', { class: 'plate' }, rows);
export const title = (text, end = null) => h('div', { class: 'title' }, h('h3', {}, text), end ? h('small', {}, end) : null);
export const badge = (name, on = false) => h('span', { class: `badge${on ? ' on' : ''}` }, icon(name));
export const words = (name, line, tone = '') => h('span', { class: 'words' }, h('b', {}, name), line ? h('small', { 'data-tone': tone }, line) : null);
export const row = ({ key, icon: symbol, on, name, line, tone, end }) => h('div', { key, class: 'row' }, symbol ? badge(symbol, on) : null, words(name, line, tone), end ? h('em', {}, end) : null);
export const big = (text, act, { kind = '', disabled = false } = {}) => h('button', { class: `big ${kind}`, type: 'button', onclick: act, disabled }, text);
export const note = (text, tone = '') => text ? h('p', { class: `note ${tone}` }, text) : null;
