// A small element builder. Text is always set as text (never parsed as HTML).
import { icon } from './icons.js';

export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (v == null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'dataset') Object.assign(el.dataset, v);
      else if (k in el && typeof v !== 'string' && k !== 'list') el[k] = v;
      else el.setAttribute(k, v === true ? '' : String(v));
    }
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false || c === true) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

export function clear(el) { while (el.firstChild) el.firstChild.remove(); return el; }
export function replace(el, ...children) { clear(el); append(el, children); return el; }

/** A real <a> that the router intercepts. */
export function link(href, props = {}, ...children) {
  return h('a', { href, 'data-nav': '', ...props }, ...children);
}

export function btn(label, { kind = 'primary', ico = null, onClick, type = 'button', disabled = false, attrs = {} } = {}) {
  return h('button', { class: `btn ${kind}`, type, onclick: onClick, disabled, ...attrs },
    ico ? icon(ico) : null, h('span', { text: label }));
}

export function linkBtn(label, href, { kind = 'primary', ico = null, attrs = {} } = {}) {
  return link(href, { class: `btn ${kind}`, ...attrs }, ico ? icon(ico) : null, h('span', { text: label }));
}

export function iconBtn(name, label, onClick, { cls = '', attrs = {} } = {}) {
  return h('button', { class: `icon-btn ${cls}`, type: 'button', 'aria-label': label, onclick: onClick, ...attrs }, icon(name));
}

export function toggle({ id, label, desc, checked, onChange, disabled = false, lead = null }) {
  const input = h('input', { type: 'checkbox', role: 'switch', id, checked: !!checked, disabled, 'aria-describedby': desc ? `${id}-d` : null });
  input.addEventListener('change', () => onChange && onChange(input.checked, input));
  return h('div', { class: 'panel-row static' },
    lead ? h('span', { class: 'lead' }, icon(lead)) : null,
    h('span', { class: 'main' },
      h('label', { for: id }, h('strong', { text: label })),
      desc ? h('span', { id: `${id}-d`, text: desc }) : null),
    h('span', { class: 'switch' }, input, h('span', { class: 'track', 'aria-hidden': 'true' })));
}

export function art(path, { cls = '', alt = '', ph = 'tv' } = {}) {
  if (path) {
    const img = h('img', { src: path, alt, loading: 'lazy', decoding: 'async', referrerpolicy: 'no-referrer' });
    img.addEventListener('error', () => { img.replaceWith(icon(ph, { size: 32 })); }, { once: true });
    return h('div', { class: `art ${cls}` }, img);
  }
  return h('div', { class: `art placeholder ${cls}` }, icon(ph, { size: 32 }));
}

export function thumb(path, { ph = 'tv', cls = '' } = {}) {
  return h('span', { class: `thumb ${cls}` }, path ? h('img', { src: path, alt: '', loading: 'lazy', decoding: 'async' }) : icon(ph));
}

export function appbar({ title, sub = null, back = null, close = null, actions = [], big = false, brand = false, titleId = 'screen-title' }) {
  const lead = back ? iconBtn('arrowLeft', 'Back', back, { cls: 'flip-rtl' })
    : close ? iconBtn('close', 'Close', close) : null;
  const t = brand ? title
    : h('h1', { class: `title${big ? ' big' : ''}`, id: titleId, tabindex: '-1' }, title, sub ? h('small', { text: sub }) : null);
  return h('header', { class: 'appbar' }, lead, t, ...actions);
}

let uid = 0;
export function nextId(prefix = 'id') { uid += 1; return `${prefix}-${uid}`; }
